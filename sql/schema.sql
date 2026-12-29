-- ============================================================
-- 气象平台数据库结构 + 行级安全（RLS）策略
-- 在 Supabase 控制台 → SQL Editor 中执行本文件（可重复执行）。
-- 全量安装使用单个事务。获取锁超时或关键约束验证失败时，回滚并检查原因。
-- ============================================================
begin;
set local lock_timeout = '4s';

-- ============================================================
-- 1. 数据集表（已有，保留）
-- ============================================================
create table if not exists public.datasets (
    id          uuid primary key default gen_random_uuid(),
    user_id     uuid not null references auth.users(id) on delete cascade,
    name        text not null,
    csv_text    text not null,
    created_at  timestamptz not null default now(),
    updated_at  timestamptz not null default now()
);

create index if not exists datasets_user_idx on public.datasets (user_id);

-- revision 是云端行版本，与 CSV 数据格式版本、浏览器工作区版本相互独立。
-- 已有行从版本 1 开始。只保留一次覆盖前的快照，沿用原行的 RLS 和删除策略。
alter table public.datasets
    add column if not exists revision bigint not null default 1,
    add column if not exists previous_name text,
    add column if not exists previous_csv_text text;

-- 安全修复（S4）：名称也占用存储，必须有长度上限，否则可以用 name 字段
-- 绕过 save_dataset 的配额（配额此前只统计 csv_text）。
do $$
begin
    if not exists (
        select 1 from pg_constraint
        where conname = 'datasets_name_len_check'
          and conrelid = 'public.datasets'::regclass
    ) then
        alter table public.datasets
            add constraint datasets_name_len_check
            check (char_length(name) between 1 and 200) not valid;
    end if;
    alter table public.datasets validate constraint datasets_name_len_check;
end $$;

alter table public.datasets enable row level security;
-- 各表授权在第 9.5 节集中声明，避免旧默认授权残留。
drop policy if exists "datasets_owner_only" on public.datasets;
create policy "datasets_owner_only"
    on public.datasets
    for all to authenticated
    using ((select auth.uid()) = user_id)
    with check ((select auth.uid()) = user_id);

create or replace function public.set_updated_at()
returns trigger language plpgsql
set search_path = pg_catalog, pg_temp
as $$
begin
    new.updated_at = now();
    return new;
end;
$$;

drop trigger if exists datasets_set_updated_at on public.datasets;
create trigger datasets_set_updated_at
    before update on public.datasets
    for each row execute function public.set_updated_at();

-- ============================================================
-- 2. profiles：每个 auth 用户一行，记录角色与存储配额
-- ============================================================
create table if not exists public.profiles (
    user_id              uuid primary key references auth.users(id) on delete cascade,
    -- role 仅作展示/预留，不参与任何 RLS；管理员能力来自服务端
    -- ADMIN_PASSWORD + service_role，不把 role 当作权限边界。
    role                 text not null default 'user',   -- 'user' | 'admin'
    storage_quota_bytes  bigint not null default 10485760,  -- 默认 10 MB
    created_at           timestamptz not null default now()
);

alter table public.profiles enable row level security;

drop policy if exists "profiles_select_self" on public.profiles;
create policy "profiles_select_self"
    on public.profiles for select to authenticated
    using ((select auth.uid()) = user_id);

-- 安全修复（P0-3）：撤销用户对自己 profiles 行的更新权限。
-- 原策略 with check 只锁了 role，未锁 storage_quota_bytes，登录用户可直接
-- UPDATE 把自己配额改成任意值，从而架空 save_dataset 里的服务端配额强制。
drop policy if exists "profiles_update_self" on public.profiles;

-- 服务角色（触发器/管理员）插入：with check(true) 让触发器可写入
-- 安全修复（P2-1）：策略限定 to service_role，避免匿名/登录角色也能插行
drop policy if exists "profiles_insert_service" on public.profiles;
create policy "profiles_insert_service"
    on public.profiles for insert
    to service_role
    with check (true);

-- ============================================================
-- 3. invite_codes：邀请码表（默认对所有客户端隐藏）
--    安全修复（R-22）：code 列存的是 SHA-256 十六进制摘要，不是明文邀请码。
--    应用侧写入与校验前都会先哈希，因此直接读库看不到任何可用邀请码。
--    迁移前遗留的明文码不再匹配，需删除后由管理员重新生成：
--        delete from public.invite_codes where used_by is null;
-- ============================================================
create table if not exists public.invite_codes (
    code       text primary key,
    created_by uuid references auth.users(id) on delete cascade,
    used_by    uuid references auth.users(id) on delete cascade,
    used_at    timestamptz,
    expires_at timestamptz not null default (now() + interval '7 days'),
    revoked_at timestamptz,
    created_at timestamptz not null default now()
);

-- 旧表升级：补有效期与作废时间。已有码统一从本次迁移起算 7 天。
alter table public.invite_codes
    add column if not exists expires_at timestamptz not null
        default (now() + interval '7 days'),
    add column if not exists revoked_at timestamptz;

-- 只修复非级联的历史外键，避免每次安装都重新扫描表。
do $$
declare
    col text;
    fk text;
begin
    foreach col in array array['created_by', 'used_by'] loop
        fk := 'invite_codes_' || col || '_fkey';
        if not exists (
            select 1 from pg_constraint
            where conrelid = 'public.invite_codes'::regclass and conname = fk
              and contype = 'f' and confrelid = 'auth.users'::regclass
              and confdeltype = 'c' and convalidated
              and conkey = array[(select attnum from pg_attribute
                                  where attrelid = 'public.invite_codes'::regclass and attname = col)]
              and confkey = array[(select attnum from pg_attribute
                                   where attrelid = 'auth.users'::regclass and attname = 'id')]
        ) then
            execute format('alter table public.invite_codes drop constraint if exists %I', fk);
            execute format('alter table public.invite_codes add constraint %I
                            foreign key (%I) references auth.users(id) on delete cascade', fk, col);
        end if;
    end loop;
end $$;

alter table public.invite_codes enable row level security;
-- 不创建任何面向 anon/authenticated 的 policy：
-- 即默认拒绝直接读取，只能通过下方 SECURITY DEFINER 函数访问。

-- ============================================================
-- 4. 触发器：新 auth 用户自动建 profiles 行（带默认配额）
-- ============================================================
create or replace function public.handle_new_user()
returns trigger
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
begin
    insert into public.profiles (user_id, role, storage_quota_bytes)
    values (new.id, 'user', 10485760)
    on conflict (user_id) do nothing;
    return new;
end;
$$;

drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created
    after insert on auth.users
    for each row execute function public.handle_new_user();

-- 安全修复（SEC-20）：触发器函数只由触发器调用，不应对客户端开放执行权。
revoke execute on function public.handle_new_user() from public, anon, authenticated;
revoke execute on function public.set_updated_at() from public, anon, authenticated;

-- 安全修复（S15）：触发器只覆盖新用户，升级前创建的账号可能没有 profiles
-- 行。这里幂等补行，保证后续的行锁一定锁得到。
insert into public.profiles (user_id)
select id from auth.users
on conflict (user_id) do nothing;

-- 2.1 schema 版本：轻量迁移标记，管理员面板与自检会显示。
create table if not exists public.schema_version (
    id         integer primary key default 1 check (id = 1),
    version    text not null,
    applied_at timestamptz not null default now()
);

alter table public.schema_version enable row level security;
-- 不建客户端策略：只有 service_role 与函数 owner 能读。

-- 版本号在文件末尾统一写入（第 12 节）：第 9 节的一次性配额迁移需要读到
-- 升级前的版本号；若在这里提前写成新版本，迁移会被误判为已完成。

-- 2.2 管理员操作审计：只允许 service_role 写入与读取，客户端无策略。
create table if not exists public.admin_audit_log (
    id          bigint generated by default as identity primary key,
    action      text not null,
    target_user uuid references auth.users(id) on delete set null,
    detail      jsonb not null default '{}'::jsonb,
    created_at  timestamptz not null default now()
);

alter table public.admin_audit_log enable row level security;

-- ============================================================
-- 5. 邀请码校验 / 认领 / 核销函数（SECURITY DEFINER）
-- ============================================================
-- 仅判断某码当前是否可用（不泄露任何码内容）。
-- used_at 在本设计中同时充当「认领时间戳」：认领后 used_at 被写入而 used_by
-- 仍为空，此时该码对其他人不可用；超过 15 分钟未核销则视为认领失效。
create or replace function public.is_invite_code_valid(p_code text)
returns boolean
language sql
security definer
set search_path = pg_catalog, pg_temp
as $$
    select exists (
        select 1 from public.invite_codes
        where code = p_code
          and used_by is null
          and revoked_at is null
          and (expires_at is null or expires_at > now())
          and (used_at is null or used_at < now() - interval '15 minutes')
    );
$$;

-- 原子认领：安全修复（P1-1）。
-- 原注册流程是「只读验码 → 建号 → 核销」三步非原子，并发持同一邀请码的两个
-- 请求可双双通过验码、各建一个账号（一码多账号）。认领用单条 UPDATE 的行锁
-- 完成，并发只有一个请求能成功，其余拿到 false。
create or replace function public.claim_invite_code(p_code text)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_count int;
begin
    if p_code is null or length(p_code) = 0 then
        return false;
    end if;
    update public.invite_codes
       set used_at = now()
     where code = p_code
       and used_by is null
       and revoked_at is null
       and (expires_at is null or expires_at > now())
       and (used_at is null or used_at < now() - interval '15 minutes');
    get diagnostics v_count = row_count;
    return v_count > 0;
end;
$$;

-- 释放认领：建号失败时回滚，让码立即可再次使用（仅 service_role 有效）。
create or replace function public.release_invite_code(p_code text)
returns void
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
begin
    if auth.role() is distinct from 'service_role' then
        return;
    end if;
    update public.invite_codes
       set used_at = null
     where code = p_code and used_by is null;
end;
$$;

-- 核销邀请码：把已认领的码绑定到新用户，返回是否成功。
-- 仅服务端可核销，且认领必须仍在有效期内。
create or replace function public.consume_invite_code(p_code text, p_user_id uuid)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_count int;
begin
    if p_user_id is null or auth.role() is distinct from 'service_role' then
        return false;
    end if;
    update public.invite_codes
       set used_by = p_user_id
     where code = p_code
       and used_at >= now() - interval '15 minutes'
       and used_by is null
       and revoked_at is null
       and (expires_at is null or expires_at > now());
    get diagnostics v_count = row_count;
    return v_count > 0;
end;
$$;

-- 安全修复（P2-2 / SEC-08）：Postgres 函数默认对 PUBLIC 授 EXECUTE，
-- Supabase 还会通过默认权限把 anon/authenticated 直接授给新函数。
-- 验码 / 认领 / 核销 / 释放全部改由服务端 service_role 代调：
-- 注册流程已经在 auth.py 里先创建了管理客户端，匿名执行权不再必要。
revoke execute on function public.is_invite_code_valid(text) from public, anon, authenticated;
revoke execute on function public.claim_invite_code(text) from public, anon, authenticated;
revoke execute on function public.consume_invite_code(text, uuid) from public, anon, authenticated;
revoke execute on function public.release_invite_code(text) from public, anon, authenticated;

grant execute on function public.is_invite_code_valid(text) to service_role;
grant execute on function public.claim_invite_code(text) to service_role;
grant execute on function public.consume_invite_code(text, uuid) to service_role;
grant execute on function public.release_invite_code(text) to service_role;

-- ============================================================
-- 6. 存储用量 / 配额查询函数（SECURITY DEFINER）
-- 安全修复（P-03）：函数内校验调用者身份，禁止查询他人数据
-- ============================================================
create or replace function public.get_storage_usage(p_user_id uuid)
returns bigint
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
begin
    if auth.role() is distinct from 'service_role'
       and (auth.uid() is null or auth.uid() <> p_user_id) then
        return 0;
    end if;
    return coalesce(
        (select sum(octet_length(csv_text)::bigint + octet_length(name)
                    + coalesce(octet_length(previous_csv_text), 0)
                    + coalesce(octet_length(previous_name), 0))
           from public.datasets
          where user_id = p_user_id), 0);
end;
$$;

create or replace function public.get_storage_quota(p_user_id uuid)
returns bigint
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_quota bigint;
begin
    if auth.role() is distinct from 'service_role'
       and (auth.uid() is null or auth.uid() <> p_user_id) then
        return 10485760; -- 返回默认配额，不泄露他人真实配额
    end if;
    select storage_quota_bytes into v_quota
      from public.profiles
     where user_id = p_user_id;
    return coalesce(v_quota, 10485760);
end;
$$;

-- 安全修复（P2-2）：先收回默认的 PUBLIC 执行权，再按需授予
revoke execute on function public.get_storage_usage(uuid) from public, anon;
revoke execute on function public.get_storage_quota(uuid) from public, anon;
grant execute on function public.get_storage_usage(uuid) to authenticated, service_role;
grant execute on function public.get_storage_quota(uuid) to authenticated, service_role;

-- ============================================================
-- 7. gfs_cache：GFS 预报跨用户 / 跨重启共享缓存
--    目的：多人查同一坐标时只打一次 Open-Meteo，降低 429 限流概率。
--    该表为共享缓存层（非敏感数据）。
--    读写均通过服务端 RPC，读取窗口 1 小时，写入时清理 6 小时前的数据。
-- ============================================================
create table if not exists public.gfs_cache (
    cache_key   text primary key,
    lat         double precision not null,
    lon         double precision not null,
    days        integer not null,
    model       text not null,
    data_json   jsonb not null,
    created_at  timestamptz not null default now()
);

-- 归属列：记录写入者，仅供审计；写入权限已收回，不再作为策略依据
alter table public.gfs_cache
    add column if not exists created_by uuid default auth.uid();

-- 安全修复（S2）：刷新时间戳。旧实现按 created_at 过滤，而 upsert 不刷新
-- created_at，导致首次写入一小时后缓存对所有人永久失效。写入只经
-- put_gfs_cache，由函数在每次写入时刷新 updated_at。
alter table public.gfs_cache
    add column if not exists updated_at timestamptz not null default now();

create index if not exists gfs_cache_created_idx on public.gfs_cache (created_at);
create index if not exists gfs_cache_updated_idx on public.gfs_cache (updated_at);

alter table public.gfs_cache enable row level security;

-- 安全修复（S13）：不再允许客户端直接 select 整表，否则任何登录用户都能
-- 枚举他人查询过的坐标。读取改为按精确 key 调 get_gfs_cache。
drop policy if exists "gfs_cache_public_read" on public.gfs_cache;
drop policy if exists "gfs_cache_auth_read" on public.gfs_cache;
drop policy if exists "gfs_cache_public_write" on public.gfs_cache;
drop policy if exists "gfs_cache_public_update" on public.gfs_cache;

-- 安全修复（S3）：写与删除全部收回。旧策略只校验 created_by 与 100KB，
-- 不校验 key 与坐标、数据内容，任意登录用户都能给别人的键投毒；而且
-- 他人无法更新自己创建的行，缓存过期后永远刷新不了。现在写入只经
-- put_gfs_cache，函数内校验 key 自洽、数据形状与大小，并清理过期行。
drop policy if exists "gfs_cache_auth_write" on public.gfs_cache;
drop policy if exists "gfs_cache_auth_update" on public.gfs_cache;
drop policy if exists "gfs_cache_prune" on public.gfs_cache;

-- 写入只允许应用服务端。RPC 内仍校验 key、坐标与数据形状，但登录用户没有
-- 执行权，因此无法直接伪造一份看起来合理的缓存。HMAC 只在签名方与写库方
-- 分离时才有额外价值，当前架构不需要。

-- 7.1 缓存写入 RPC（SECURITY DEFINER，仅 service_role 可调）
create or replace function public.put_gfs_cache(
    p_key text,
    p_lat double precision,
    p_lon double precision,
    p_days integer,
    p_model text,
    p_data jsonb
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid uuid := auth.uid();
    v_match text[];
    v_lat_key numeric;
    v_lon_key numeric;
begin
    -- 应用服务端用 service_role 写入；唯一合法调用方就是 service_role。
    -- 安全修复（SEC-18）：原判断对 authenticated 也会放行，唯一屏障只剩执行权。
    if auth.role() is distinct from 'service_role' then
        return false;
    end if;
    if p_key is null or left(p_key, 13) <> 'gfs_fc_cache_'
       or length(p_key) > 200 then
        return false;
    end if;
    if p_lat is null or p_lon is null
       or p_lat < -90 or p_lat > 90
       or p_lon < -180 or p_lon > 180 then
        return false;
    end if;
    -- 预报时效 1..16 天；历史验证窗口可能更长，这里只做安全范围限制。
    if p_days is null or p_days < 1 or p_days > 366 then
        return false;
    end if;
    if p_model is null or length(p_model) = 0 or length(p_model) > 40 then
        return false;
    end if;
    if p_data is null or jsonb_typeof(p_data) <> 'array' then
        return false;
    end if;
    if jsonb_array_length(p_data) < 1 or jsonb_array_length(p_data) > 1000 then
        return false;
    end if;
    if octet_length(p_data::text) > 100000 then
        return false;
    end if;
    -- key 形如 gfs_fc_cache_{version}_{lat:.4f}_{lon:.4f}_{window}_{model}
    -- 经纬度必须与入参一致，杜绝任意键与跨坐标投毒。
    begin
        v_match := regexp_match(
            p_key,
            '^gfs_fc_cache_[^_]+_(-?[0-9]+\.[0-9]+)_(-?[0-9]+\.[0-9]+)_');
        if v_match is null then
            return false;
        end if;
        v_lat_key := v_match[1]::numeric;
        v_lon_key := v_match[2]::numeric;
    exception when others then
        return false;
    end;
    if abs(v_lat_key - p_lat::numeric) > 0.0001
       or abs(v_lon_key - p_lon::numeric) > 0.0001 then
        return false;
    end if;
    if right(p_key, length(p_model) + 1) <> ('_' || p_model) then
        return false;
    end if;
    if exists (
        select 1
          from jsonb_array_elements(p_data) as elem(value)
         where jsonb_typeof(elem.value) <> 'object'
            or elem.value ->> 'timestamp' is null
    ) then
        return false;
    end if;
    -- 清理过期行：读取只认 1 小时内的 updated_at，6 小时前的行不会再被读到。
    delete from public.gfs_cache
     where updated_at < now() - interval '6 hours';
    insert into public.gfs_cache
        (cache_key, lat, lon, days, model, data_json,
         created_by, created_at, updated_at)
    values
        (p_key, p_lat, p_lon, p_days, p_model, p_data,
         v_uid, now(), now())
    on conflict (cache_key) do update
        set data_json = excluded.data_json,
            updated_at = now();
    return true;
end;
$$;

revoke execute on function public.put_gfs_cache(
    text, double precision, double precision, integer, text, jsonb)
    from public, anon, authenticated;
grant execute on function public.put_gfs_cache(
    text, double precision, double precision, integer, text, jsonb)
    to service_role;

-- 7.2 缓存读取 RPC（SECURITY DEFINER）
--     只按精确 key 返回一行 data_json，不再暴露整表；登录用户无法枚举
--     他人查询过的坐标与 created_by。
create or replace function public.get_gfs_cache(p_key text)
returns jsonb
language sql
security definer
set search_path = pg_catalog, pg_temp
as $$
    select data_json
      from public.gfs_cache
     where cache_key = p_key
       and left(p_key, 13) = 'gfs_fc_cache_'
       and updated_at >= now() - interval '1 hour'
     limit 1;
$$;

-- 安全修复（SEC-25）：读取也收归服务端。登录用户不再能按可预测 key
-- 探测「某坐标最近 1 小时是否被他人查询过」；缓存内容是公开天气数据，
-- 由 service_role 读取不扩大数据面。
revoke execute on function public.get_gfs_cache(text) from public, anon, authenticated;
grant execute on function public.get_gfs_cache(text) to service_role;

-- ============================================================
-- 8. save_dataset：带配额强制的数据集写入函数（SECURITY DEFINER）
--    安全修复（P-12）：配额校验从「客户端预检」移到数据库强制，
--    并撤销 authenticated 对 datasets 表的直插/直改权限，
--    杜绝绕过应用直接写大 CSV 的存储滥用路径。
-- ============================================================
-- 旧客户端仍可用三参新建。禁止保留绕过行版本核验的旧覆盖入口。
drop function if exists public.save_dataset(uuid, text, text);
create or replace function public.save_dataset(
    p_dataset_id uuid,
    p_name text,
    p_csv text,
    p_expected_revision bigint default null
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid uuid := auth.uid();
    v_used bigint := 0;
    v_quota bigint := 10485760;
    v_new_bytes bigint;
    v_row_id uuid;
    v_revision bigint;
    v_before_bytes bigint;
    v_unchanged boolean;
    v_count int;
begin
    if v_uid is null then
        return jsonb_build_object('ok', false, 'error', '未登录');
    end if;
    if p_name is null or length(p_name) = 0 or p_csv is null then
        return jsonb_build_object('ok', false, 'error', '参数缺失');
    end if;
    if char_length(p_name) > 200 then
        return jsonb_build_object('ok', false, 'error', '名称过长');
    end if;
    v_new_bytes := octet_length(p_csv)::bigint + octet_length(p_name);
    -- 老用户可能没有 profiles 行，先幂等补行再锁。
    insert into public.profiles (user_id) values (v_uid)
    on conflict (user_id) do nothing;
    -- 安全修复（SEC-01）：先取锁，再统计。原实现先统计后取锁，
    -- READ COMMITTED 下并发事务都用加锁前的旧用量通过校验，配额被绕过。
    select storage_quota_bytes into v_quota
      from public.profiles where user_id = v_uid
       for update;
    v_quota := coalesce(v_quota, 10485760);

    -- 锁内统计（并发事务已串行化，这里读到的一定是最新已提交值）
    select count(*) into v_count
      from public.datasets where user_id = v_uid;
    -- 插入场景限制数据集数量；更新不设限，避免历史超额用户无法修改已有数据。
    if p_dataset_id is null and v_count >= 200 then
        return jsonb_build_object('ok', false, 'error', '数据集数量已达上限');
    end if;
    if p_dataset_id is not null then
        select revision, octet_length(csv_text)::bigint + octet_length(name),
               name = p_name and csv_text = p_csv
          into v_revision, v_before_bytes, v_unchanged
          from public.datasets
         where id = p_dataset_id and user_id = v_uid
           for update;
        if not found then
            return jsonb_build_object('ok', false, 'error', '数据集不存在或无权修改');
        end if;
        if p_expected_revision is distinct from v_revision then
            return jsonb_build_object('ok', false, 'error', '版本冲突');
        end if;
        -- 重复保存相同内容不应挤掉可恢复的上一版，也不增加用量。
        if v_unchanged then
            return jsonb_build_object('ok', true, 'id', p_dataset_id, 'revision', v_revision);
        end if;
        v_new_bytes := v_new_bytes + v_before_bytes;
    end if;
    select coalesce(sum(octet_length(csv_text)::bigint + octet_length(name)
                         + coalesce(octet_length(previous_csv_text), 0)
                         + coalesce(octet_length(previous_name), 0)), 0)
      into v_used
      from public.datasets
     where user_id = v_uid
       and (p_dataset_id is null or id <> p_dataset_id);
    if v_used + v_new_bytes > v_quota then
        return jsonb_build_object('ok', false, 'error', '配额不足');
    end if;
    if p_dataset_id is null then
        insert into public.datasets (user_id, name, csv_text)
        values (v_uid, p_name, p_csv)
        returning id, revision into v_row_id, v_revision;
    else
        update public.datasets
           set previous_name = name, previous_csv_text = csv_text,
               name = p_name, csv_text = p_csv, revision = revision + 1
         where id = p_dataset_id and user_id = v_uid and revision = p_expected_revision
        returning id, revision into v_row_id, v_revision;
        if v_row_id is null then
            return jsonb_build_object('ok', false, 'error', '版本冲突');
        end if;
    end if;
    return jsonb_build_object('ok', true, 'id', v_row_id, 'revision', v_revision);
end;
$$;

-- 安全修复（P2-2）：先收回默认的 PUBLIC 执行权，再按需授予
revoke execute on function public.save_dataset(uuid, text, text, bigint) from public, anon;
grant execute on function public.save_dataset(uuid, text, text, bigint) to authenticated, service_role;

-- ============================================================
-- 9. 读图配额：按用户、按天的次数与 token 双维度限制
--    背景：读图调用使用部署方的 API 密钥，任何被邀请用户的每次调用都计费在
--    部署方账上。此前只有浏览器会话级的计数，刷新即归零，既不能作为成本控制，
--    也没有对象可供管理员按用户调配。
--    安全要求（重要）：
--      1. 三个函数内部一律以 auth.uid() 判定身份，**不接受调用方传入 user_id**，
--         否则可以伪造或清空他人计数；
--      2. token 增量钳到非负，否则登录用户传负数即可把自己的用量改回去；
--      3. 计数只能经这三个函数改动，表的直插/直改权限对客户端全部撤销。
--    时区：以 Asia/Shanghai 划分自然日，与用户的直觉一致（UTC 会在早上 8 点翻篇）。
-- ============================================================

alter table public.profiles
    add column if not exists vision_calls_per_day       integer not null default 10,
    add column if not exists vision_tokens_per_day      bigint  not null default 80000,
    add column if not exists vision_max_tokens_per_call integer not null default 20000;

-- 2026-10-22 起 vision_max_tokens_per_call 不再作为配额使用：单次调用不设固定
-- token 上限，只受当日 token 余额约束。本列保留以兼容旧版客户端与回滚，应用侧
-- 不再读取。

-- 列默认值只影响之后新插入的行；已有行必须显式改默认值，否则管理员面板里
-- 未单独设置过配额的用户会继续沿用旧默认（5 次 / 100,000 token）。
alter table public.profiles
    alter column vision_calls_per_day  set default 10,
    alter column vision_tokens_per_day set default 80000;

-- 9.0 一次性数据迁移（2026-10-22）：把仍停留在旧默认值的用户改为新默认。
--     不覆盖管理员单独调整过的配额；以 schema_version 为闸门，重跑 schema.sql
--     不会再执行，避免把管理员后来刻意设回 5 次 / 100,000 的用户又改掉。
do $$
declare
    v_version text;
begin
    select version into v_version from public.schema_version where id = 1;
    if v_version is null or v_version < '2026-10-22' then
        update public.profiles
           set vision_calls_per_day  = 10,
               vision_tokens_per_day = 80000
         where vision_calls_per_day  = 5
           and vision_tokens_per_day = 100000;
    end if;
end $$;

create table if not exists public.vision_usage (
    user_id           uuid    not null references auth.users(id) on delete cascade,
    day               date    not null default ((now() at time zone 'Asia/Shanghai')::date),
    calls             integer not null default 0,
    prompt_tokens     bigint  not null default 0,
    completion_tokens bigint  not null default 0,
    reasoning_tokens  bigint  not null default 0,
    total_tokens      bigint  not null default 0,
    updated_at        timestamptz not null default now(),
    primary key (user_id, day)
);

create index if not exists vision_usage_day_idx on public.vision_usage (day);

-- F05：外部调用期间也占用预算；未知用量保留预算，禁止超时自动返还。
alter table public.vision_usage add column if not exists reserved_tokens bigint not null default 0
    check (reserved_tokens >= 0);
create table if not exists public.vision_calls (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references auth.users(id) on delete cascade,
    day date not null,
    budget bigint not null check (budget > 0),
    settled boolean not null default false,
    charged_tokens bigint,
    created_at timestamptz not null default now()
);
alter table public.vision_calls enable row level security;

alter table public.vision_usage enable row level security;

-- 只读自己那行；写入一律经函数，故不建 insert/update 策略
drop policy if exists "vision_usage_select_self" on public.vision_usage;
create policy "vision_usage_select_self"
    on public.vision_usage for select
    to authenticated
    using ((select auth.uid()) = user_id);

-- 9.1 查询今日配额状态（只读，不改计数）
create or replace function public.get_vision_quota()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid      uuid := auth.uid();
    v_day      date := (now() at time zone 'Asia/Shanghai')::date;
    v_calls    integer;
    v_tokens   bigint;
    v_max_call integer;
    v_used_c   integer := 0;
    v_used_t   bigint := 0;
    v_reserved bigint := 0;
begin
    if v_uid is null then
        return jsonb_build_object('ok', false, 'error', '未登录');
    end if;
    select vision_calls_per_day, vision_tokens_per_day, vision_max_tokens_per_call
      into v_calls, v_tokens, v_max_call
      from public.profiles where user_id = v_uid;
    v_calls    := coalesce(v_calls, 10);
    v_tokens   := coalesce(v_tokens, 80000);
    v_max_call := coalesce(v_max_call, 20000);

    select calls, total_tokens, reserved_tokens into v_used_c, v_used_t, v_reserved
      from public.vision_usage where user_id = v_uid and day = v_day;
    v_used_c := coalesce(v_used_c, 0);
    v_used_t := coalesce(v_used_t, 0);
    v_reserved := coalesce(v_reserved, 0);

    return jsonb_build_object(
        'ok', true,
        'calls_limit', v_calls,
        'calls_used', v_used_c,
        'calls_remaining', greatest(v_calls - v_used_c, 0),
        'tokens_limit', v_tokens,
        'tokens_used', v_used_t,
        'tokens_remaining', greatest(v_tokens - v_used_t - v_reserved, 0),
        'tokens_reserved', v_reserved,
        'max_tokens_per_call', v_max_call,
        'day', v_day
    );
end;
$$;

-- 9.2 同一行锁内先验证最低预算，再占用次数和剩余额度。旧调用方必须先升级。
drop function if exists public.begin_vision_call();
create or replace function public.begin_vision_call(p_min_tokens bigint)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid      uuid := auth.uid();
    v_day      date := (now() at time zone 'Asia/Shanghai')::date;
    v_calls    integer;
    v_tokens   bigint;
    v_max_call integer;
    v_used_c   integer;
    v_used_t   bigint;
    v_reserved bigint;
    v_budget bigint;
    v_call_id uuid;
begin
    if v_uid is null then
        return jsonb_build_object('ok', false, 'allowed', false, 'message', '未登录');
    end if;
    if p_min_tokens is null or p_min_tokens < 1 then
        return jsonb_build_object('ok', false, 'allowed', false, 'message', '缺少有效的最低预算');
    end if;
    -- 老用户可能没有 profiles 行，先幂等补行再锁。
    insert into public.profiles (user_id) values (v_uid)
    on conflict (user_id) do nothing;
    -- 锁住本用户的 profiles 行，串行化并发调用（与 save_dataset 同法）
    select vision_calls_per_day, vision_tokens_per_day, vision_max_tokens_per_call
      into v_calls, v_tokens, v_max_call
      from public.profiles where user_id = v_uid
       for update;
    v_calls    := coalesce(v_calls, 10);
    v_tokens   := coalesce(v_tokens, 80000);
    v_max_call := coalesce(v_max_call, 20000);

    select calls, total_tokens, reserved_tokens into v_used_c, v_used_t, v_reserved
      from public.vision_usage where user_id = v_uid and day = v_day
       for update;
    v_used_c := coalesce(v_used_c, 0);
    v_used_t := coalesce(v_used_t, 0);
    v_reserved := coalesce(v_reserved, 0);
    v_budget := greatest(v_tokens - v_used_t - v_reserved, 0);

    if v_used_c >= v_calls then
        return jsonb_build_object('ok', true, 'allowed', false, 'reason', 'calls',
            'message', format('今日读图次数已用完（%s 次）。次日重置，或请管理员调整配额。', v_calls),
            'calls_limit', v_calls, 'calls_used', v_used_c, 'calls_remaining', 0,
            'tokens_limit', v_tokens, 'tokens_used', v_used_t,
            'tokens_remaining', greatest(v_tokens - v_used_t - v_reserved, 0),
            'max_tokens_per_call', v_max_call, 'day', v_day);
    end if;
    if v_budget <= 0 then
        return jsonb_build_object('ok', true, 'allowed', false, 'reason', 'tokens',
            'message', format('今日读图 token 余额不足或已有请求占用预算（%s）。请等待当前请求完成。', v_tokens),
            'calls_limit', v_calls, 'calls_used', v_used_c,
            'calls_remaining', greatest(v_calls - v_used_c, 0),
            'tokens_limit', v_tokens, 'tokens_used', v_used_t, 'tokens_remaining', 0,
            'max_tokens_per_call', v_max_call, 'day', v_day);
    end if;

    if v_budget < p_min_tokens then
        return jsonb_build_object('ok', true, 'allowed', false, 'reason', 'insufficient_budget',
            'message', format('本次至少需要 %s token，当前可用 %s。未请求模型，不扣次数。', p_min_tokens, v_budget),
            'calls_limit', v_calls, 'calls_used', v_used_c,
            'calls_remaining', greatest(v_calls - v_used_c, 0),
            'tokens_limit', v_tokens, 'tokens_used', v_used_t, 'tokens_remaining', v_budget,
            'tokens_reserved', v_reserved, 'max_tokens_per_call', v_max_call, 'day', v_day);
    end if;

    insert into public.vision_usage (user_id, day, calls, reserved_tokens)
    values (v_uid, v_day, 1, v_budget)
    on conflict (user_id, day) do update
        set calls = public.vision_usage.calls + 1,
            reserved_tokens = public.vision_usage.reserved_tokens + excluded.reserved_tokens,
            updated_at = now();

    insert into public.vision_calls (user_id, day, budget)
    values (v_uid, v_day, v_budget) returning id into v_call_id;

    return jsonb_build_object('ok', true, 'allowed', true, 'message', '',
        'calls_limit', v_calls, 'calls_used', v_used_c + 1,
        'calls_remaining', greatest(v_calls - v_used_c - 1, 0),
        'tokens_limit', v_tokens, 'tokens_used', v_used_t,
        'tokens_remaining', 0, 'reserved_tokens', v_budget, 'call_id', v_call_id,
        'max_tokens_per_call', v_max_call, 'day', v_day);
end;
$$;

-- 9.3 保留旧函数签名以兼容脚本重跑；其执行权已全部撤销，客户端必须升级。
create or replace function public.record_vision_usage(
    p_prompt bigint, p_completion bigint, p_reasoning bigint, p_total bigint)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid uuid := auth.uid();
    v_day date := (now() at time zone 'Asia/Shanghai')::date;
    v_p   bigint := greatest(coalesce(p_prompt, 0), 0);
    v_c   bigint := greatest(coalesce(p_completion, 0), 0);
    v_r   bigint := greatest(coalesce(p_reasoning, 0), 0);
    v_t   bigint := greatest(coalesce(p_total, 0), 0);
begin
    if v_uid is null then
        return jsonb_build_object('ok', false, 'error', '未登录');
    end if;
    if v_t = 0 then
        v_t := v_p + v_c;
    end if;
    insert into public.vision_usage
        (user_id, day, prompt_tokens, completion_tokens, reasoning_tokens, total_tokens)
    values (v_uid, v_day, v_p, v_c, v_r, v_t)
    on conflict (user_id, day) do update
        set prompt_tokens     = public.vision_usage.prompt_tokens + excluded.prompt_tokens,
            completion_tokens = public.vision_usage.completion_tokens + excluded.completion_tokens,
            reasoning_tokens  = public.vision_usage.reasoning_tokens + excluded.reasoning_tokens,
            total_tokens      = public.vision_usage.total_tokens + excluded.total_tokens,
            updated_at        = now();
    return public.get_vision_quota();
end;
$$;

-- 安全修复（沿用 P2-2 的做法）：先收回默认的 PUBLIC 执行权，再按需授予
revoke execute on function public.get_vision_quota() from public, anon;
revoke execute on function public.begin_vision_call(bigint) from public, anon;
revoke execute on function public.record_vision_usage(bigint, bigint, bigint, bigint) from public, anon;
grant execute on function public.get_vision_quota() to authenticated, service_role;
grant execute on function public.begin_vision_call(bigint) to authenticated, service_role;
-- 旧版自报用量不能释放预留；关闭旧入口，部署前必须更新客户端。
revoke execute on function public.record_vision_usage(bigint, bigint, bigint, bigint)
    from authenticated, service_role;

-- 只有可信服务端可结算，避免用户伪造零用量释放预算。
drop function if exists public.settle_vision_call(uuid, bigint, bigint, bigint, bigint);
create or replace function public.settle_vision_call(
    p_call_id uuid, p_prompt bigint, p_completion bigint, p_reasoning bigint, p_total bigint,
    p_not_submitted boolean default false)
returns jsonb language plpgsql security definer set search_path = pg_catalog, pg_temp
as $$
declare
    v_call public.vision_calls%rowtype;
    v_uid uuid;
    v_p bigint := greatest(coalesce(p_prompt, 0), 0);
    v_c bigint := greatest(coalesce(p_completion, 0), 0);
    v_r bigint := greatest(coalesce(p_reasoning, 0), 0);
    v_t bigint;
begin
    if coalesce(auth.role(), '') <> 'service_role' then
        raise exception 'service_role required' using errcode = '42501';
    end if;
    select user_id into v_uid from public.vision_calls where id = p_call_id;
    if v_uid is null then
        return jsonb_build_object('ok', false, 'error', 'unknown call');
    end if;
    -- 和 begin 保持相同锁顺序，幂等且按原始调用日结算。
    perform 1 from public.profiles where user_id = v_uid for update;
    select * into v_call from public.vision_calls where id = p_call_id for update;
    if not found then
        return jsonb_build_object('ok', false, 'error', 'unknown call');
    end if;
    if v_call.settled then
        return jsonb_build_object('ok', true, 'already_settled', true);
    end if;
    -- 只允许服务端确认在发送前停止的调用撤销次数。已发出但零用量的请求仍计次。
    if p_not_submitted and (p_total is distinct from 0 or p_prompt is distinct from 0
                            or p_completion is distinct from 0 or p_reasoning is distinct from 0) then
        return jsonb_build_object('ok', false, 'error', 'invalid pre-submit cancellation');
    end if;
    -- 网络超时/响应未带 usage：按预留全额计入，防止失败风暴返还预算。
    v_t := case when p_total is null then v_call.budget
                else greatest(p_total, v_p + v_c, 0) end;
    update public.vision_usage
       set calls = calls - case when p_not_submitted then 1 else 0 end,
           reserved_tokens = reserved_tokens - v_call.budget,
           total_tokens = total_tokens + v_t,
           prompt_tokens = prompt_tokens + v_p,
           completion_tokens = completion_tokens + v_c,
           reasoning_tokens = reasoning_tokens + v_r, updated_at = now()
     where user_id = v_call.user_id and day = v_call.day
       and reserved_tokens >= v_call.budget
       and calls > 0;
    if not found then
        return jsonb_build_object('ok', false, 'error', 'missing reservation');
    end if;
    update public.vision_calls set settled = true, charged_tokens = v_t where id = p_call_id;
    return jsonb_build_object('ok', true, 'charged_tokens', v_t, 'day', v_call.day);
end;
$$;
revoke execute on function public.settle_vision_call(uuid, bigint, bigint, bigint, bigint, boolean)
    from public, anon, authenticated;
grant execute on function public.settle_vision_call(uuid, bigint, bigint, bigint, bigint, boolean) to service_role;

-- 管理员按用户调配额：profiles 的 update 权限此前已从 authenticated 撤销
-- （见第 2 节的 P0-3 修复），因此只有 service_role（管理员面板）能改这三列。

-- ============================================================
-- 9.4 出站请求配额（SEC-02）
--     背景：本应用所有用户共用一个出口 IP，Open-Meteo 免费配额按来源共享；
--     旧实现没有服务端限额，任意登录用户改 0.01° 坐标触发 rerun 即可打光全站日配额。
--     设计：与读图配额同构，按用户/自然日原子占用，默认 200 次/日。
-- ============================================================

alter table public.profiles
    add column if not exists outbound_calls_per_day integer not null default 200;

create table if not exists public.outbound_usage (
    user_id    uuid not null references auth.users(id) on delete cascade,
    day        date not null default ((now() at time zone 'Asia/Shanghai')::date),
    calls      integer not null default 0,
    updated_at timestamptz not null default now(),
    primary key (user_id, day)
);

alter table public.outbound_usage enable row level security;
-- 计数只经函数改动，客户端不直接读写

create or replace function public.begin_outbound_call()
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    v_uid    uuid := auth.uid();
    v_day    date := (now() at time zone 'Asia/Shanghai')::date;
    v_limit  integer;
    v_used   integer;
begin
    if v_uid is null then
        return jsonb_build_object('ok', false, 'allowed', false, 'message', '未登录');
    end if;
    -- 老用户可能没有 profiles 行，先幂等补行再锁
    insert into public.profiles (user_id) values (v_uid)
    on conflict (user_id) do nothing;
    -- 锁住 profiles 行，串行化同一用户的并发占用
    select outbound_calls_per_day into v_limit
      from public.profiles where user_id = v_uid
       for update;
    v_limit := coalesce(v_limit, 200);

    -- 持有同一用户的档案行锁，拒绝时不再先加一又减一，也不创建零用量行。
    select coalesce((select calls from public.outbound_usage
                     where user_id = v_uid and day = v_day), 0) into v_used;
    if v_used >= v_limit then
        return jsonb_build_object(
            'ok', true, 'allowed', false,
            'message', format('今日外部数据请求次数已用完（%s 次），次日 0 点重置。', v_limit),
            'used', v_used, 'limit', v_limit);
    end if;
    insert into public.outbound_usage (user_id, day, calls)
    values (v_uid, v_day, 1)
    on conflict (user_id, day) do update
        set calls = public.outbound_usage.calls + 1,
            updated_at = now()
    returning calls into v_used;

    return jsonb_build_object(
        'ok', true, 'allowed', true, 'used', v_used, 'limit', v_limit);
end;
$$;

revoke execute on function public.begin_outbound_call() from public, anon;
grant execute on function public.begin_outbound_call() to authenticated, service_role;

-- ============================================================
-- 9.5 业务表与审计序列的授权清单。旧库与关闭默认授权的新库使用同一组客户端权限。
-- 不改变其他应用或未来对象的默认权限。
revoke all on public.datasets, public.profiles, public.invite_codes,
    public.gfs_cache, public.vision_usage, public.vision_calls,
    public.admin_audit_log, public.schema_version, public.outbound_usage
    from public, anon, authenticated;
grant select, delete on public.datasets to authenticated;
grant select on public.profiles, public.vision_usage to authenticated;

-- 管理面板检查表结构、读取用量、生成或作废邀请码、调整配额、追加审计。
grant select on public.datasets, public.profiles, public.invite_codes,
    public.gfs_cache, public.vision_usage, public.admin_audit_log to service_role;
grant insert, update on public.invite_codes to service_role;
grant update on public.profiles to service_role;
grant insert on public.admin_audit_log to service_role;
do $$
declare
    seq regclass := pg_get_serial_sequence('public.admin_audit_log', 'id')::regclass;
begin
    execute format('revoke all on sequence %s from public, anon, authenticated', seq);
    execute format('grant usage on sequence %s to service_role', seq);
end $$;

-- ============================================================
-- 10. 安全自检：把线上 RLS、函数执行权、表级写权限汇总成 jsonb
--    管理员面板解锁后调用，与仓库声明的边界逐项比对。只授予 service_role，
--    避免把安全配置暴露给普通登录用户。
-- ============================================================
create or replace function public.security_selfcheck()
returns jsonb
language sql
security definer
set search_path = pg_catalog, pg_temp
as $$
    select jsonb_build_object(
        'schema_version', (select version from public.schema_version where id = 1),
        'rls', (
            select coalesce(
                       jsonb_object_agg(c.relname, c.relrowsecurity),
                       '{}'::jsonb)
              from pg_class c
              join pg_namespace n on n.oid = c.relnamespace
             where n.nspname = 'public' and c.relkind = 'r'
        ),
        'functions', (
            select coalesce(jsonb_object_agg(proname, grants), '{}'::jsonb)
              from (
                  select proname,
                         jsonb_build_object(
                             'anon', bool_or(anon_exec),
                             'authenticated', bool_or(auth_exec),
                             'service_role', bool_or(sr_exec)) as grants
                    from (
                        select p.proname,
                               has_function_privilege('anon', p.oid, 'EXECUTE') as anon_exec,
                               has_function_privilege('authenticated', p.oid, 'EXECUTE') as auth_exec,
                               has_function_privilege('service_role', p.oid, 'EXECUTE') as sr_exec
                          from pg_proc p
                          join pg_namespace n on n.oid = p.pronamespace
                         where n.nspname = 'public' and p.prokind = 'f'
                    ) fn
                   group by proname
              ) grouped
        ),
        'policies', (
            select coalesce(
                       jsonb_agg(jsonb_build_object(
                           'table', tablename,
                           'name', policyname,
                           'cmd', cmd,
                           'roles', roles,
                           'qual', qual,
                           'with_check', with_check
                       ) order by tablename, policyname),
                       '[]'::jsonb)
              from pg_policies
             where schemaname = 'public'
        ),
        'definer_functions', (
            select coalesce(jsonb_object_agg(proname, info), '{}'::jsonb)
              from (
                  select p.proname,
                         jsonb_build_object(
                             'signatures', count(*),
                             'security_definer', bool_and(p.prosecdef),
                             'search_path', max(array_to_string(p.proconfig, ','))
                         ) as info
                    from pg_proc p
                    join pg_namespace n on n.oid = p.pronamespace
                   where n.nspname = 'public' and p.prokind = 'f'
                   group by p.proname
              ) df
        ),
        'audit_sequence_exposed', (
            select bool_or(has_sequence_privilege(r::name,
                       pg_get_serial_sequence('public.admin_audit_log', 'id'),
                       'USAGE, SELECT, UPDATE'))
              from (values ('anon'), ('authenticated')) as roles(r)
        ),
        'table_privileges', (
            select coalesce(
                       jsonb_object_agg(
                           t || '.' || r || '.' || pv,
                           case when pv = 'MAINTAIN' and current_setting('server_version_num')::int < 170000
                                then false
                                else has_table_privilege(r::name, 'public.' || t, pv)
                           end),
                       '{}'::jsonb)
              from (values ('datasets'), ('profiles'), ('invite_codes'),
                           ('gfs_cache'), ('vision_usage'), ('vision_calls'),
                           ('admin_audit_log'), ('schema_version'),
                           ('outbound_usage')) as tabs(t)
             cross join (values ('anon'), ('authenticated')) as roles(r)
             cross join (values ('SELECT'), ('INSERT'), ('UPDATE'),
                          ('DELETE'), ('TRUNCATE'), ('REFERENCES'),
                          ('TRIGGER'), ('MAINTAIN')) as privs(pv)
        )
    );
$$;

revoke execute on function public.security_selfcheck() from public, anon, authenticated;
grant execute on function public.security_selfcheck() to service_role;

-- ============================================================
-- 11. 数据完整性 CHECK 约束（可重复执行）
--     应用层与 RPC 已做校验；这里再加一层，防止 service_role 或控制台
--     误写入非法角色、负配额、越界坐标与超大缓存。
-- ============================================================
do $$
declare
    c record;
begin
    for c in
        select * from (values
            ('public.datasets', 'datasets_revision_check',
             $c$revision >= 1 and ((previous_name is null and previous_csv_text is null)
                 or (previous_name is not null and char_length(previous_name) between 1 and 200
                     and previous_csv_text is not null and revision > 1))$c$),
            ('public.profiles', 'profiles_role_check',
             $c$"role" in ('user', 'admin')$c$),
            ('public.profiles', 'profiles_storage_quota_check',
             $c$storage_quota_bytes >= 0$c$),
            ('public.profiles', 'profiles_vision_calls_check',
             $c$vision_calls_per_day >= 0$c$),
            ('public.profiles', 'profiles_vision_tokens_check',
             $c$vision_tokens_per_day >= 0$c$),
            ('public.profiles', 'profiles_vision_max_call_check',
             $c$vision_max_tokens_per_call > 0$c$),
            ('public.profiles', 'profiles_outbound_calls_check',
             $c$outbound_calls_per_day >= 0$c$),
            ('public.outbound_usage', 'outbound_usage_calls_check',
             $c$calls >= 0$c$),
            ('public.gfs_cache', 'gfs_cache_lat_check',
             $c$lat between -90 and 90$c$),
            ('public.gfs_cache', 'gfs_cache_lon_check',
             $c$lon between -180 and 180$c$),
            ('public.gfs_cache', 'gfs_cache_days_check',
             $c$days between 1 and 366$c$),
            ('public.gfs_cache', 'gfs_cache_model_check',
             $c$char_length(model) between 1 and 40$c$),
            ('public.gfs_cache', 'gfs_cache_payload_check',
             $c$octet_length(data_json::text) <= 100000$c$),
            ('public.vision_usage', 'vision_usage_calls_check',
             $c$calls >= 0$c$),
            ('public.vision_usage', 'vision_usage_prompt_check',
             $c$prompt_tokens >= 0$c$),
            ('public.vision_usage', 'vision_usage_completion_check',
             $c$completion_tokens >= 0$c$),
            ('public.vision_usage', 'vision_usage_reasoning_check',
             $c$reasoning_tokens >= 0$c$),
            ('public.vision_usage', 'vision_usage_total_check',
             $c$total_tokens >= 0$c$),
            ('public.invite_codes', 'invite_codes_expiry_check',
             $c$expires_at is null or expires_at > created_at$c$)
        ) as v(tbl, cname, expr)
    loop
        if not exists (
            select 1 from pg_constraint
            where conname = c.cname and conrelid = c.tbl::regclass
        ) then
            execute format(
                'alter table %s add constraint %I check (%s) not valid',
                c.tbl, c.cname, c.expr);
        end if;
        execute format('alter table %s validate constraint %I', c.tbl, c.cname);
    end loop;
end $$;

-- ============================================================
-- 12. schema 版本写入
--     必须放在文件末尾：第 9 节的一次性迁移以本行旧版本号为闸门，
--     提前写入新版本会让迁移被误判为已完成。脚本中途失败时版本保持旧值，
--     重跑会重新执行迁移，符合预期。
-- ============================================================
insert into public.schema_version (id, version)
values (1, '2026-12-29')
on conflict (id) do update
    set version = excluded.version,
        applied_at = now();

commit;
