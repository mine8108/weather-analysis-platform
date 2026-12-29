import {api, download, esc, toast, go, state, refresh, table, imageBlob} from './common.js';

// Keep unsubmitted text in this tab only. No report or input is written to browser storage.
const drafts = Object.create(null);
let owner = state.user?.id;
function clearDrafts() {
  delete drafts.vision;
  delete drafts.codec;
}
document.addEventListener('session-refresh', () => {
  if (owner !== state.user?.id) clearDrafts();
  owner = state.user?.id;
});
document.addEventListener('module-reset', e => { delete drafts[e.detail]; });
window.addEventListener('pagehide', clearDrafts);

function useRemaining(errors, count) {
  const message = errors.join('\n');
  if (!count) { toast(message, 'error'); return false; }
  return window.confirm(message + '\n\n跳过以上文件，继续使用其余 ' + count + ' 张图片？取消会保留原有选择。');
}

const number = n => Number(n || 0).toLocaleString('zh-CN');
const pictures = (files, scope) => files.map((f, i) =>
  `<figure data-index="${i}" ${i ? 'hidden' : ''}>
    <img data-image="/api/vision/image/${scope}/${esc(f.sha256)}/${i}" alt="${esc(f.name)}">
    <figcaption>图 ${i + 1} · ${esc(f.name)} · ${f.width} × ${f.height} px</figcaption>
  </figure>`).join('');
const choices = files => files.map((f, i) =>
  `<option value="${i}">图 ${i + 1} · ${esc(f.name)}</option>`).join('');
function showImage(container, index) {
  container.querySelectorAll('figure').forEach((el, i) => { el.hidden = i !== index; });
  container.querySelector('select').value = String(index);
  const img=container.querySelector('figure:not([hidden]) img[data-image]');
  if(!img)return;
  const path=img.dataset.image;
  delete img.dataset.image;
  imageBlob(path).then(blob=>{
    if(!img.isConnected)return;
    const url=URL.createObjectURL(blob);
    img.onload=img.onerror=()=>URL.revokeObjectURL(url);
    img.src=url;
  }).catch(error=>{
    if(img.isConnected){img.dataset.image=path;toast(error.message,'error');}
  });
}

function renderReport(panel, data) {
  const result = data.result;
  if (!result) { panel.replaceChildren(); return; }
  const {model, meta} = result;
  const files = model.source_images;
  panel.innerHTML = `
    <div class="row v-bar">
      <h2>读图报告</h2>
      <div class="row">
        <button data-format="docx">导出 Word</button><button data-format="md">Markdown</button>
        <button data-format="txt">保存原始输出</button>
      </div>
    </div>
    <p class="muted">${esc(meta.generated)} · ${esc(meta.scope)} · AI 提取内容，请结合原图核查</p>
    <p class="v-change" hidden>输入已更改，下方仍是上一次生成的结果和图像。</p>
    <div class="v-review">
      <article class="panel v-findings">
        ${model.structured ? `<h3>核心结论</h3>${model.findings.map((f,i) => `
          <div class="v-finding">
            <small>0${i+1} · ${f.kind === 'visible' ? '图面描述' : '条件性推断'}</small>
            <p>${esc(f.text)}</p>
            <div class="row">${f.evidence_ids.map(id => `<button data-proof="${esc(id)}">依据 ${esc(id)}</button>`).join('')}</div>
          </div>`).join('')}` : `<h3>展示说明</h3><p>${esc(model.format_notice)}</p>`}
        ${model.evidence.length ? `<h3>原图依据</h3>${model.evidence.map(e => `
          <div class="v-finding"><button data-proof="${esc(e.id)}">${esc(e.id)} · ${esc(e.location)}</button>
          <p>${esc(e.feature)}</p></div>`).join('')}` : ''}
      </article>
      <article class="panel v-proof">
        <h3>原图核对</h3>
        ${data.frozen ? `<select aria-label="选择报告原图">${choices(files)}</select>
          ${pictures(files,'result')}<div class="v-current-proof"></div>` :
          '<p class="muted">本次会话没有原图。按原顺序重新上传相同图片，可恢复图面核对和 Word 插图。</p>'}
      </article>
    </div>
    ${model.limitations.length ? `<div class="panel"><h3>不确定性与补充信息</h3>
      ${model.limitations.map(l => `<p><b>${esc(l.id)} · ${esc(l.missing)}</b><br>${esc(l.impact)}<br>
        <span class="muted">建议补充 ${esc(l.next_input)}</span></p>`).join('')}</div>` : ''}
    <details class="panel" ${model.structured ? '' : 'open'}><summary>完整解读</summary>
      ${model.sections.map(s => `<h3>${esc(s.title)}</h3><p class="v-body">${esc(s.body)}</p>`).join('')}
    </details>
    <details class="panel"><summary>模型原始输出</summary><pre>${esc(model.raw_response)}</pre></details>`;
  const proof = panel.querySelector('.v-proof');
  const select = proof.querySelector('select');
  if (select) showImage(proof, 0);
  if (select) select.onchange = () => {
    showImage(proof, Number(select.value));
    proof.querySelector('.v-current-proof').textContent = '';
  };
  panel.querySelectorAll('[data-proof]').forEach(btn => btn.addEventListener('click', () => {
    if (select) {
      const e = model.evidence.find(x => x.id === btn.dataset.proof);
      showImage(proof, files.findIndex(f => f.id === e.image_id));
      proof.querySelector('.v-current-proof').textContent = `${e.id} · ${e.location}　${e.feature}`;
    }
    proof.scrollIntoView({block: 'nearest'});
  }));
  panel.querySelectorAll('[data-format]').forEach(btn => btn.addEventListener('click', async () => {
    btn.disabled = true;
    try {
      await download('/api/vision/export', {format: btn.dataset.format, id: result.id}, `气象读图解析报告.${btn.dataset.format}`);
    } catch (err) { toast(err.message, 'error'); }
    finally { btn.disabled = false; }
  }));
}

export async function renderVision(root) {
  const data = await api('/api/vision/status', {});
  if (!root.isConnected) return;
  root.innerHTML = `<div class="vision-page stack">
    <header><h1>AI 读图解析</h1><p class="muted">对照原图提取关键要素，核查图面依据与解读边界。</p></header>
    <div class="v-columns">
      <section class="panel stack">
        <div class="row v-bar"><h2>气象图像</h2><button class="v-clear" hidden>清空图片</button></div>
        <div class="v-gallery"></div>
        <label class="v-drop">
          <img src="static/weather/brand-cloud.png" alt="">
          <strong>选择图片或拖放至此</strong>
          <span>PNG、JPEG、WebP · 最多 5 张</span><span>单图 ≤ 1.5 MiB，合计 ≤ 7.5 MiB</span>
          <input type="file" multiple accept="image/png,image/jpeg,image/webp" aria-label="上传气象图">
        </label>
        <div class="v-files"></div>
      </section>
      <section class="panel stack">
        <h2>解读设置</h2>
        <label>解读模型<select class="v-profile">${Object.entries(data.profiles).map(([key, profile]) =>
          `<option value="${esc(key)}">${esc(profile.label)}${profile.ready || state.offline ? '' : ' · 未配置'}</option>`).join('')}</select></label>
        <label>解读关注点<textarea maxlength="500" rows="4" placeholder="例如，关注 500 hPa 形势图中的槽脊位置及其演变。"></textarea></label>
        <div class="v-quota"></div>
        <p class="muted v-hint"></p>
        <button class="primary v-generate">生成读图解析</button>
        <p class="muted">点击生成会将图像、文件名和补充说明发送给所选模型服务商。上传预览不调用模型。</p>
      </section>
    </div>
    <div class="v-progress" role="status" aria-live="polite"></div>
    <div class="v-result stack"></div>
    <details class="panel"><summary>读图范围与使用说明</summary>
      <p>可上传天气图、卫星云图、雷达回波和模式形势图。请保留图例、时次、层次和单位，便于逐项核查。</p>
      <p>默认使用 DeepSeek Flash，也可选择 GPT-6.3 Astra。每次只将图片发送给所选服务商。Astra 在后台解读，刷新进度只会取回原任务。连续 3 次读取失败或提交满 180 秒后可手动查看进度，也可确认结束本地追踪。</p>
      <p>图片长边至少 200 像素，最多 1,600 万像素。超过 1,600 像素的长边会等比例缩小。计费以服务商提供的实际用量为准，未知用量会保留整笔预算。</p>
    </details>
  </div>`;
  const $ = selector => root.querySelector(selector);
  const drop = $('.v-drop'), input = $('input[type=file]'), generate = $('.v-generate');
  const profile = $('.v-profile'), note = $('textarea'), progress = $('.v-progress');
  const gallery = $('.v-gallery'), clear = $('.v-clear'), result = $('.v-result');
  const draftProfile = drafts.vision?.profile;
  profile.value = data.profiles[draftProfile] ? draftProfile : data.profile;
  note.value = drafts.vision?.note ?? data.note;
  let busy = false, timer, cooldownUntil = Date.now() + data.cooldown * 1000;
  let changed = Boolean(data.result && data.result.unchanged === false);
  const sync = () => {
    const q = data.quota;
    const imageBudget = $('.v-image-budget');
    if (imageBudget) imageBudget.textContent = profile.value === 'deepseek'
      ? `图像最多 ${number(data.images.length * data.deepseekImageLimit)} token`
      : `图像粗估 ${number(data.estimate)} token`;
    const seconds = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000));
    const text = note.value.trim();
    const minimum = data.minimumBudget[profile.value] +
      (text ? data.notePrefixBytes + new TextEncoder().encode(text).length : 0);
    const reason = state.offline ? '离线模式可预览图片，生成报告需要登录并连接读图服务。' :
      !data.profiles[profile.value].ready ? '该模型暂未配置，请联系管理员。' :
      !q ? '暂时无法核对配额，请稍后重试。' :
      data.pending ? '已有任务待处理，请查看下方进度。' :
      q.calls_remaining > 0 && !q.tokens_remaining && q.tokens_reserved > 0 ? '其他任务正在占用额度，请等待结算后重新打开读图页。' :
      !q.calls_remaining || !q.tokens_remaining ? '今日配额已用完，次日北京时间零点重置。' :
      data.attempts >= data.maxAttempts ? '本会话尝试次数已达上限。' :
      seconds ? `${seconds} 秒后可再次生成。` :
      !data.images.length ? '请先添加气象图。' :
      q.tokens_remaining < minimum ?
        `本次至少需要 ${number(minimum)} token，当前可用 ${number(q.tokens_remaining)}。未请求模型，不扣次数。可精简输入后再核对，或等北京时间零点重置。` : '';
    $('.v-hint').textContent = reason;
    generate.disabled = busy || Boolean(reason);
    clear.disabled = input.disabled = busy || Boolean(data.pending);
    note.disabled = profile.disabled = busy;
    const notice = $('.v-change');
    if (notice) notice.hidden = !(changed || note.value !== data.note || profile.value !== data.result.profile);
  };
  const render = () => {
    const files = data.images, q = data.quota;
    clear.hidden = !files.length;
    drop.classList.toggle('v-compact', !!files.length);
    gallery.innerHTML = files.length ? `<select aria-label="预览待解读图片">${choices(files)}</select>${pictures(files, 'draft')}` : '';
    if (files.length) {
      showImage(gallery,0);
      gallery.querySelector('select').onchange = e => showImage(gallery, Number(e.target.value));
    }
    $('.v-files').innerHTML = files.length ? `<details><summary>已就绪 ${files.length} 张 · <span class="v-image-budget"></span></summary>
      ${table(files.map(f => ({文件名:f.name, '原始 KiB': f.orig_kb, '提交 KiB': f.new_kb, 尺寸:`${f.width} × ${f.height}`})))}</details>` : '';
    $('.v-quota').innerHTML = q ? `<div class="row v-bar"><b>今日用量</b><span>${number(q.calls_used)} / ${number(q.calls_limit)} 次</span></div>
      <progress value="${Number(q.tokens_used) + Number(q.tokens_reserved || 0)}" max="${Number(q.tokens_limit) || 1}"></progress>
      <span>${number(q.tokens_used)} / ${number(q.tokens_limit)} token · 预留 ${number(q.tokens_reserved)}</span>
      <p class="muted">本会话 ${data.attempts} / ${data.maxAttempts} 次 · 已核实用量 ${number(data.usage?.total)} token</p>` : '';
    renderReport(result, data);
    progress.replaceChildren();
    const pending = data.pending;
    if (pending) {
      const unknown = pending.status === 'unknown', settling = pending.status === 'settling';
      const info = unknown ? '尚未收到可靠的任务编号，原预算已保留。请先核对任务及用量。' :
        settling ? '原任务用量待结算，预算仍保留。重试结算不会重新调用模型。' :
        pending.canStop ? '已暂停自动查询。可继续手动取回原任务，或确认结束追踪。未知用量按整笔预留预算计入原调用日。' :
        pending.retry ? '读取进度暂未成功，仍在追踪同一次任务。' :
        pending.automatic ? '模型正在后台解读，完成后将自动显示。' : '任务可在后台继续，点击查看最新进度。';
      const activeModel = data.profiles[pending.profile]?.label;
      progress.innerHTML = `<div class="panel row v-bar"><span>${activeModel ? `<b>${esc(activeModel)}</b> · ` : ''}${info}</span><div class="row">
        ${!unknown || !pending.canStop ? `<button data-check>${settling ? '重试结算' : '查看最新进度'}</button>` : ''}
        ${pending.canStop ? '<button class="danger" data-end-tracking>结束本地追踪</button>' : ''}
      </div></div>`;
      progress.querySelector('[data-check]')?.addEventListener('click', () => poll(null));
      progress.querySelector('[data-end-tracking]')?.addEventListener('click', () => {
        if (window.confirm('结束追踪后，工作台将无法再取回该任务。服务商可能仍在运行和计费。未知用量会按整笔预留预算计入原调用日，今日余额可能用尽。确认结束本地追踪？')) {
          poll(pending.id);
        }
      });
    } else if (data.notice) progress.textContent = data.notice;
    sync();
    schedule();
  };
  function schedule() {
    clearTimeout(timer);
    if (!root.isConnected || busy) return;
    if (data.pending?.automatic) timer = setTimeout(() => poll(null), 4500);
    else if (cooldownUntil > Date.now()) timer = setTimeout(() => {
      if (root.isConnected) { sync(); schedule(); }
    }, 1000);
  }
  async function action(path, body, message) {
    if (busy || !root.isConnected) return;
    busy = true;
    sync();
    clearTimeout(timer);
    progress.textContent = message;
    const oldId = data.result?.id;
    try {
      let update = await api('/api/vision/' + path, body);
      if (update.reviewKey) {
        const accept = root.isConnected && useRemaining(update.rejected, update.count);
        update = await api('/api/vision/upload?review=1', {key: update.reviewKey, accept});
        if (!accept) return;
      }
      if (!root.isConnected) return;
      Object.assign(data, update);
      if ('cooldown' in update) cooldownUntil = Date.now() + update.cooldown * 1000;
      if (path.startsWith('upload')) changed = true;
      if (update.result && 'unchanged' in update.result) changed = !update.result.unchanged;
      else if (data.result?.id !== oldId) changed = false;
    } catch (err) {
      toast(err.message, 'error');
      data.notice = err.message;
      if (data.pending) data.pending.automatic = false;
    } finally {
      busy = false;
      if (root.isConnected) render();
    }
  }
  const poll = ack => action('poll', ack ? {ack, confirmStop:true} : {}, '正在核对原任务…');
  const upload = files => {
    if (!files.length || input.disabled) return;
    if (files.length > 5) {
      toast('每次最多选择 5 张图片。', 'error');
      return;
    }
    const form = new FormData();
    const errors = [];
    for (const f of files) {
      if (!f.size) errors.push(f.name + ' · 文件为空');
      else if (f.size > 1.5 * 1024 * 1024) errors.push(f.name + ' · 文件大于 1.5 MiB');
      else form.append('images', f);
    }
    if (errors.length && !useRemaining(errors, files.length - errors.length)) return;
    action('upload', form, '正在校验图片格式与尺寸…');
  };
  input.addEventListener('change', () => { upload([...input.files]); input.value = ''; });
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('v-hover'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('v-hover'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('v-hover'); upload([...e.dataTransfer.files]); });
  clear.addEventListener('click', () => action('upload?clear=1', {}, '正在清空…'));
  generate.addEventListener('click', () => action('generate',
    {key: data.key, profile: profile.value, note: note.value}, '正在核对配额并提交图片，请勿重复提交…'));
  function edit() {
    drafts.vision = {profile: profile.value, note: note.value};
    sync();
  }
  note.addEventListener('input', edit);
  profile.addEventListener('change', edit);
  render();
}

const examples = {
  SYNOP: 'AAXX 26081 54511 11580 81805 10240 20120 30180 60001 70000',
  METAR: 'METAR ZBAA 260800Z 18005MPS 9999 SCT030 24/12 Q1018',
};
const fields = {
  station_id: ['站点', ''], timestamp: ['报文时间', 'UTC'], temperature: ['气温', '°C'],
  dewpoint: ['露点', '°C'], pressure: ['气压', 'hPa'], wind_speed: ['风速', 'm/s'],
  wind_direction: ['风向', '°'], visibility: ['能见度', 'km'], cloud_cover: ['云量', '成'],
  weather_code: ['天气码', ''], precipitation: ['降水量', 'mm'],
};
function display(result, key) {
  const value = result.values[key];
  if (value == null) return '—';
  if (key === 'visibility' && result.type === 'METAR' && result.sources[key]?.token === '9999') return '≥ 10';
  if (key === 'timestamp') return value.slice(0, 16).replace('T', ' ');
  return typeof value === 'number' ? String(Number(value.toFixed(3))) : value;
}

export async function renderCodec(root) {
  const initial = await api('/api/codec');
  if (!root.isConnected) return;
  let result = initial.result, type = drafts.codec?.type ?? result?.type ?? 'SYNOP';
  root.innerHTML = `<div class="vision-page stack">
    <header><h1>报文解码</h1><p class="muted">逐组核对站点、时间和观测要素，将解码记录追加到当前数据。</p></header>
    <div class="v-codec">
      <section class="panel stack">
        <h2>原始报文</h2>
        <div class="tabs"><button data-kind="SYNOP">SYNOP 地面</button><button data-kind="METAR">METAR 航空</button></div>
        <label>粘贴气象报文<textarea maxlength="4096" spellcheck="false" rows="6"></textarea></label>
        <div class="row v-bar"><button class="v-example">填入示例</button><button class="primary v-decode">解码报文</button></div>
        <p class="muted">报文时间以 UTC 表示，年月取距离当前时刻最近的合法月份。处理历史报文时，请先核对年月。</p>
        <details><summary>支持范围</summary><p>支持 SYNOP 基本段和 METAR、SPECI 常用实况组。趋势、备注和扩展段仅保留原文，不追加为实况。阵风和分层云况需自行核对。</p></details>
      </section>
      <section class="v-output stack" aria-live="polite"></section>
    </div>
  </div>`;
  const $ = s => root.querySelector(s);
  const output = $('.v-output'), input = $('textarea'), decode = $('.v-decode');
  input.value = drafts.codec?.raw ?? result?.raw ?? '';
  function sync() {
    input.placeholder = examples[type];
    root.querySelectorAll('[data-kind]').forEach(button => {
      button.classList.toggle('active', button.dataset.kind === type);
      button.setAttribute('aria-pressed', String(button.dataset.kind === type));
    });
    decode.disabled = !input.value.trim();
    if (result && $('.v-add')) {
      const stale = result.type !== type || result.raw !== input.value;
      $('.v-stale').hidden = !stale;
      $('.v-add').disabled = stale || !result.canAdd || result.added || result.duplicate;
    }
  }
  function draw() {
    if (!result) {
      output.innerHTML = `<div class="panel v-await">
        <img src="static/weather/brand-cloud.png" alt="">
        <h2>等待解码</h2><p class="muted">输入一条报文或填入示例，即可查看各字段对应的原文编码。</p></div>`;
      return;
    }
    const rows = Object.keys(result.values).map(k => ({
      字段: fields[k][0], 解码值: display(result,k), 单位: fields[k][1],
      原文编码: result.sources[k]?.token || '—', 序号: (result.sources[k]?.index ?? -1) + 1,
    }));
    output.innerHTML = `<article class="panel stack">
      <p class="v-stale" hidden>输入已调整，请重新解码后再追加。</p>
      <div class="row v-bar"><h2>${esc(result.values.station_id || '未知站点')}</h2>
        <span class="muted">${esc(result.type)} · 已识别 ${rows.length} 个字段</span></div>
      <div class="v-metrics">${['temperature','pressure','wind_speed','visibility'].map(k =>
        `<div><span>${fields[k][0]} · ${fields[k][1]}</span><strong>${esc(display(result,k))}</strong></div>`).join('')}</div>
      ${rows.length ? table(rows) : ''}
      ${result.extension ? `<p class="muted">${result.type === 'METAR'?'趋势或备注':'扩展段'}（不计入实况）　${esc(result.extension)}</p>` : ''}
      ${result.unparsed.length ? `<p class="muted">未解析词组　${result.unparsed.map(x => `${x.index} · ${esc(x.token)}`).join('，')}</p>` : ''}
      ${!result.canAdd ? '<p class="error">未完整识别站点、时间与观测要素，请核对原文。</p>' : ''}
      <p class="muted">追加时将 UTC 时间转换为北京时间。METAR 的 9999 表示能见度至少 10 km，原始数据沿用解析器兼容值。</p>
      <div class="row"><button class="primary v-add">${result.added ? '已加入当前数据' : result.duplicate ? '当前数据已有同站同时记录' : state.dataset ? '追加至当前数据' : '创建当前数据'}</button>
        ${result.added || result.duplicate ? '<button class="v-view">查看数据</button>' : ''}</div>
    </article>
    <details class="panel"><summary>核对原文与 JSON</summary>
      <pre>${esc(result.raw)}</pre><pre>${esc(JSON.stringify(result.values, null, 2))}</pre>
      <div class="row"><button data-copy="0">复制原文</button><button data-copy="1">复制 JSON</button></div>
    </details>`;
    output.querySelectorAll('[data-copy]').forEach(btn => btn.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(btn.dataset.copy === '0' ? result.raw : JSON.stringify(result.values, null, 2));
        toast('已复制。', 'success');
      } catch { toast('请在上方选中文本后复制。'); }
    }));
    $('.v-view')?.addEventListener('click', () => go('import'));
    $('.v-add').addEventListener('click', async e => {
      e.target.disabled = true;
      try {
        const response = await api('/api/codec/append', {id:result.id,expectedRevision:state.revision});
        result.added = true;
        await refresh();
        toast(`已添加记录，当前共有 ${number(response.rows)} 行。`, 'success');
      } catch (err) { toast(err.message, 'error'); }
      if (root.isConnected) { draw(); sync(); }
    });
  }
  function edit() {
    drafts.codec = {type, raw: input.value};
    sync();
  }
  root.querySelectorAll('[data-kind]').forEach(btn => btn.addEventListener('click', () => {type = btn.dataset.kind; edit();}));
  $('.v-example').addEventListener('click', () => { input.value = examples[type]; edit(); });
  input.addEventListener('input', edit);
  decode.addEventListener('click', async () => {
    decode.disabled = true;
    try {
      result = (await api('/api/codec/decode', {type, raw:input.value})).result;
      if (root.isConnected) draw();
    } catch (err) { toast(err.message, 'error'); }
    finally { sync(); }
  });
  draw();
  sync();
}
