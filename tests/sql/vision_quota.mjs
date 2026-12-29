// Real PostgreSQL SQL execution, emulated Auth claims, no production connection.
import { PGlite } from '@electric-sql/pglite';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
const db = new PGlite();
await db.exec(`
create role anon; create role authenticated; create role service_role bypassrls;
grant usage on schema public to anon, authenticated, service_role;
alter default privileges in schema public grant all on tables to anon, authenticated, service_role;
alter default privileges in schema public grant all on sequences to anon, authenticated, service_role;
alter default privileges in schema public grant execute on functions to anon, authenticated, service_role;
create schema auth; grant usage on schema auth to anon, authenticated, service_role;
create table auth.users (id uuid primary key);
create function auth.uid() returns uuid language sql stable as
$$select nullif(current_setting('review.uid', true), '')::uuid$$;
create function auth.role() returns text language sql stable as
$$select coalesce(nullif(current_setting('review.role', true), ''), 'authenticated')$$;
`);
const schema = readFileSync(new URL('../../sql/schema.sql', import.meta.url), 'utf8');
// Optional rehearsal of the exact deployment delta on a disposable old database.
if (process.env.WEATHER_BASE_SCHEMA && process.env.WEATHER_PATCH) {
  await db.exec(readFileSync(process.env.WEATHER_BASE_SCHEMA, 'utf8'));
  await db.exec(`alter function public.set_updated_at() reset search_path;
    create policy gfs_cache_public_update on public.gfs_cache for update using (true) with check (true);
    create policy gfs_cache_public_write on public.gfs_cache for insert with check (true);
    insert into auth.users values ('00000000-0000-0000-0000-000000000003');
    update public.profiles set storage_quota_bytes = 0 where user_id='00000000-0000-0000-0000-000000000003';
  `);
  await db.exec('begin;\n' + readFileSync(process.env.WEATHER_PATCH, 'utf8') + '\ncommit;');
  assert.equal((await db.query('select storage_quota_bytes as quota from public.profiles')).rows[0].quota, 0);
  console.log('PASS: old schema with policy drift upgraded, zero quota preserved');
} else {
  await db.exec(schema);
}
const check = (await db.query('select public.security_selfcheck() as r')).rows[0].r;
assert.equal(check.schema_version,'2026-12-29');
assert.equal(check.policies.length, 4);
assert.equal(check.audit_sequence_exposed, false);
assert.deepEqual(Object.keys(check.table_privileges).filter(k => check.table_privileges[k]).sort(),
  ['datasets.authenticated.DELETE','datasets.authenticated.SELECT','profiles.authenticated.SELECT','vision_usage.authenticated.SELECT']);
assert.equal(Object.keys(check.table_privileges).length,144);
assert.ok(Object.values(check.definer_functions).every(f=>f.signatures===1 && f.search_path==='search_path=pg_catalog, pg_temp'));
console.log('PASS: application grants, trigger and function paths, policies, audit sequence');
if (process.env.WEATHER_CHECK_OUTPUT) {
  const {writeFileSync} = await import('node:fs');
  writeFileSync(process.env.WEATHER_CHECK_OUTPUT, JSON.stringify(check));
}
const uid = '00000000-0000-0000-0000-000000000001';
const uid2 = '00000000-0000-0000-0000-000000000002';
await db.exec(`insert into auth.users values ('${uid}'), ('${uid2}');
select set_config('review.uid', '${uid}', false); set role authenticated;`);
const call = async (sql, args=[]) => (await db.query(sql, args)).rows[0].r;
const beginVision = (minimum=6000) => call('select public.begin_vision_call($1) as r', [minimum]);
await assert.rejects(db.query('select public.begin_vision_call()'), /does not exist/);
for (const minimum of [0, -1, null]) assert.equal((await beginVision(minimum)).ok, false);
await db.exec(`reset role; update public.profiles set vision_tokens_per_day=100 where user_id='${uid}'; set role authenticated;`);
const short = await beginVision();
assert.equal(short.reason, 'insufficient_budget');
assert.equal(short.tokens_remaining, 100);
assert.equal(short.calls_used, 0);
assert.equal((await call('select public.get_vision_quota() as r')).tokens_reserved, 0);
await db.exec('reset role;');
assert.equal((await db.query('select count(*)::int as n from public.vision_calls where user_id=$1',[uid])).rows[0].n, 0);
await db.exec(`update public.profiles set vision_tokens_per_day=80000 where user_id='${uid}'; set role authenticated;`);
console.log('PASS: missing or insufficient minimum budget cannot reserve tokens or consume attempts');
const aborted = await beginVision(80000);
const cancel = (total=0) => call('select public.settle_vision_call($1,0,0,0,$2,true) as r', [aborted.call_id,total]);
await assert.rejects(cancel(), /permission denied/);
await db.exec("reset role; set role service_role; select set_config('review.role','service_role',false);");
assert.equal((await cancel(null)).ok,false);
assert.equal((await cancel(1)).ok,false);
assert.equal((await cancel()).charged_tokens,0);
assert.equal((await cancel()).already_settled,true);
await db.exec("reset role; set role authenticated; select set_config('review.role','authenticated',false);");
assert.equal((await call('select public.get_vision_quota() as r')).calls_used,0);
console.log('PASS: only trusted, known pre-submit cancellations restore one attempt exactly once');
const first = await beginVision();
assert.equal(first.allowed, true);
assert.equal(first.reserved_tokens, 80000);
const second = await beginVision();
assert.equal(second.allowed, false);
assert.equal(second.reason, 'tokens');
assert.equal((await call('select public.get_vision_quota() as r')).tokens_remaining, 0);
console.log('PASS: interleaved starts cannot spend the same budget twice');

await assert.rejects(db.query('select public.settle_vision_call($1,0,0,0,0)', [first.call_id]), /permission denied/);
await assert.rejects(db.query('select public.record_vision_usage(0,0,0,0)'), /permission denied/);
await assert.rejects(db.query('update public.vision_calls set settled=true'), /permission denied/);
console.log('PASS: authenticated callers cannot forge settlement or release reservations');

await db.exec("reset role; set role service_role; select set_config('review.role','service_role',false);");
const settle = (id, total) => call('select public.settle_vision_call($1,0,0,0,$2) as r', [id, total]);
await settle(first.call_id, 72000);
assert.equal((await settle(first.call_id, 72000)).already_settled, true);
await db.exec("reset role; set role authenticated; select set_config('review.role','authenticated',false);");
const raced = await beginVision(8001);
assert.equal(raced.allowed, false);
assert.equal(raced.calls_used, 1);
assert.equal(raced.tokens_remaining, 8000);
const third = await beginVision(8000);
assert.equal(third.reserved_tokens, 8000);
await db.exec("reset role; set role service_role; select set_config('review.role','service_role',false);");
await settle(third.call_id, null); // unknown usage conservatively consumes the full reservation
await db.exec("reset role; set role authenticated; select set_config('review.role','authenticated',false);");
const quota = await call('select public.get_vision_quota() as r');
assert.equal(quota.tokens_used, 80000);
assert.equal(quota.tokens_remaining, 0);
assert.equal(quota.tokens_reserved, 0);
console.log('PASS: idempotent settlement, unused-budget release, unknown-usage accounting');

await db.exec(`reset role; update public.profiles set vision_calls_per_day=2 where user_id='${uid}'; set role authenticated;`);
const denied = await beginVision();
assert.equal(denied.allowed, false);
assert.equal(denied.reason, 'calls');
assert.match(denied.message, /2 次/);
console.log('PASS: exhausted calls return a denial without format exceptions');

// Cross-day settlement must change the call's original day, not today's counter.
await db.exec(`reset role; select set_config('review.uid','${uid2}',false); set role authenticated;`);
const old = await beginVision();
await db.exec(`reset role;
update public.vision_usage set day=day-1 where user_id='${uid2}';
update public.vision_calls set day=day-1 where id='${old.call_id}';
set role service_role; select set_config('review.role','service_role',false);`);
await settle(old.call_id, 1000);
const previous = (await db.query('select total_tokens,reserved_tokens from public.vision_usage where user_id=$1',[uid2])).rows[0];
assert.equal(previous.total_tokens, 1000);
assert.equal(previous.reserved_tokens, 0);
await db.exec("reset role; set role authenticated; select set_config('review.role','authenticated',false);");
assert.equal((await call('select public.get_vision_quota() as r')).tokens_remaining, 80000);
console.log('PASS: cross-day settlement preserves the original accounting day');

await db.exec(`reset role; update public.profiles set vision_calls_per_day=5, vision_tokens_per_day=100000 where user_id='${uid2}';`);
await db.exec(schema);
const profile = (await db.query('select vision_calls_per_day,vision_tokens_per_day from public.profiles where user_id=$1',[uid2])).rows[0];
assert.equal(profile.vision_calls_per_day, 5);
assert.equal(profile.vision_tokens_per_day, 100000);
await db.exec(`insert into public.datasets(user_id,name,csv_text) values ('${uid}','one','x'),('${uid2}','two','x');
select set_config('review.uid','${uid}',false); set role authenticated;`);
assert.deepEqual((await db.query('select name from public.datasets')).rows, [{name:'one'}]);
console.log('PASS: schema rerun preserves custom quotas and dataset RLS isolation');
const outgoing = () => call('select public.begin_outbound_call() as r');
await db.exec(`reset role; update public.profiles set outbound_calls_per_day=0 where user_id='${uid}'; set role authenticated;`);
assert.equal((await outgoing()).allowed, false);
await db.exec(`reset role; update public.profiles set outbound_calls_per_day=1 where user_id='${uid}'; set role authenticated;`);
assert.equal((await outgoing()).allowed, true);
assert.equal((await outgoing()).used, 1);
const saved = await call("select public.save_dataset(null,'demo','data') as r");
assert.equal(saved.ok, true);
assert.equal(saved.revision, 1);
const current = async () => (await db.query(
  'select name,csv_text,revision::integer,previous_name,previous_csv_text from public.datasets where id=$1', [saved.id])).rows[0];
const update = (name,content,revision) => call('select public.save_dataset($1,$2,$3,$4) as r',
  [saved.id,name,content,revision]);
const usage = async () => Number(await call('select public.get_storage_usage($1) as r',[uid]));
const before = await usage();
const a = await current(), b = await current();
assert.equal((await update('观测','data+A',a.revision)).revision, 2);
assert.equal(await usage(), before + Buffer.byteLength('观测data+A'));
const afterA = await current();
assert.equal(afterA.previous_csv_text,'data');
assert.equal(afterA.previous_name,'demo');
assert.equal((await update('demo','data+B',b.revision)).error, '版本冲突');
assert.equal((await call("select public.save_dataset($1,'demo','old client') as r", [saved.id])).error, '版本冲突');
assert.equal((await update('观测','data+A',afterA.revision)).revision,2);
assert.deepEqual(await current(), afterA);
assert.equal((await db.query('delete from public.datasets where id=$1 and revision=$2 returning id',
  [saved.id,b.revision])).rows.length,0);
const copy = await call("select public.save_dataset(null,'B','data+B') as r");
assert.equal(copy.ok,true);
assert.notEqual(copy.id,saved.id);
assert.deepEqual(await current(), afterA);
console.log('PASS: stale edits and deletes blocked, same-content save keeps previous version, save-as isolated');

// Quota includes one historical copy, and every other row's current and historical bytes.
const exact = await usage();
await db.exec(`reset role; update public.profiles set storage_quota_bytes=${exact} where user_id='${uid}'; set role authenticated;`);
assert.equal((await update('demo','data!',2)).error,'配额不足');
assert.equal((await call("select public.save_dataset(null,'x','y') as r")).error,'配额不足');
assert.deepEqual(await current(),afterA);
assert.equal(await usage(),exact);
// Restoring the previous version is a normal, version-checked write and keeps A's work recoverable.
assert.equal((await update(afterA.previous_name,afterA.previous_csv_text,2)).revision,3);
const restored = await current();
assert.deepEqual(restored,{name:'demo',csv_text:'data',revision:3,previous_name:'观测',previous_csv_text:'data+A'});
assert.equal(await usage(),exact);
await db.exec(`reset role; select set_config('review.uid','${uid2}',false); set role authenticated;`);
assert.equal(await current(),undefined);
assert.equal((await update('demo','not mine',3)).ok,false);
await db.exec('reset role');
await db.exec(schema);
await db.exec(`select set_config('review.uid','${uid}',false); set role authenticated;`);
assert.deepEqual(await current(),restored);
assert.equal(await usage(),exact);
assert.equal(await call('select public.get_storage_quota($1)::integer as r',[uid]),exact);
assert.equal((await update('demo','x',3)).revision,4);
assert.equal(await usage(),exact - Buffer.byteLength('观测data+A') + Buffer.byteLength('demox'));
console.log('PASS: one-version restore, quota and tenant isolation survive schema rerun');
await db.exec("reset role; set role service_role; select set_config('review.role','service_role',false);");
await db.exec("insert into public.invite_codes(code) values ('test'); insert into public.admin_audit_log(action) values ('test')");
const consume = () => call("select public.consume_invite_code('test',$1) as r",[uid]);
assert.equal(await consume(),false);
assert.equal(await call("select public.claim_invite_code('test') as r"),true);
assert.equal(await consume(),true);
assert.equal(await consume(),false);
await db.exec(`reset role; insert into public.vision_calls(id,user_id,day,budget)
  values ('${uid}', '${uid}', current_date - 10, 10);`);
assert.equal((await settle(uid, 1)).ok,false);
assert.equal((await db.query('select settled from public.vision_calls where id=$1',[uid])).rows[0].settled,false);
console.log('PASS: outbound limits, dataset updates, claim consumption and missing reservations');
await db.close();
