import {api, download, esc, toast, go, state, refresh, plot, table} from './common.js';

const base = '/api/observations/';
const filter = () => ({range: state.dateRange, focus: state.obsStation || null});
let currentRevision, draftRows = [], lastMode = 'dashboard', reportStyle = 'professional';
function syncRevision() {
  if (state.revision !== currentRevision) {
    currentRevision = state.revision;
    state.obsStation = '';
    draftRows = [];
    lastMode = 'dashboard';
  }
}
document.addEventListener('session-refresh', syncRevision);
document.addEventListener('module-reset', ({detail}) => {
  if (detail === 'charts') lastMode = 'dashboard';
  if (detail === 'export') reportStyle = 'professional';
});
const glyphs = {
  cloud: 'M7 18H6a5 5 0 0 1-1-9.9A7 7 0 0 1 18.7 8A5 5 0 0 1 19 18h-2 M12 20V10m-3.5 3.5 3.5-3.5 3.5 3.5',
  pencil: 'M3 21l1-5L17 3a2 2 0 0 1 3 0l1 1a2 2 0 0 1 0 3L8 20zM15 5l4 4',
  globe: 'M22 12a10 10 0 1 0-20 0 10 10 0 1 0 20 0M2 12h20M12 2c6 2 6 18 0 20-6-2-6-18 0-20',
  layers: 'M2 6a10 4 0 1 0 20 0 10 4 0 1 0-20 0M2 6v12a10 4 0 0 0 20 0V6M2 12a10 4 0 0 0 20 0',
  clock: 'M22 12a10 10 0 1 0-20 0 10 10 0 1 0 20 0M12 6v6l4 2',
  file: 'M5 2h10l5 5v15H5zM14 2v6h6',
  book: 'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  down: 'M12 2v14m-6-6 6 6 6-6M3 21h18'
};
const icon = name => `<svg class="obs-icon" aria-hidden="true" width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="${glyphs[name]}"/></svg>`;
const $ = (root, selector) => root.querySelector(selector);
const all = (root, selector) => [...root.querySelectorAll(selector)];
const heading = (title, subtitle, action='') => `<div class="obs-heading"><div><h1>${title}</h1><p class="muted">${subtitle}</p></div>${action}</div>`;
const options = (labels, selected) => Object.entries(labels).map(([value,label]) =>
  `<option value="${esc(value)}" ${value===selected?'selected':''}>${esc(label)}</option>`).join('');
const check = (name, key, label, selected=false) => `<label class="obs-check"><input type="checkbox" name="${name}" value="${esc(key)}" ${selected?'checked':''}>${esc(label)}</label>`;
const metric = (name, value) => `<div><span class="muted">${esc(name)}</span><strong>${esc(value)}</strong></div>`;
const count = n => Number(n).toLocaleString('zh-CN');
const list = items => items.length ? `<ul>${items.map(v=>`<li>${esc(v).replaceAll('**','')}</li>`).join('')}</ul>` : '';
const request = (path, body) => api(base + path, body);
const save = (path, body) => download(base + path, body);
const submit = (form, fn) => form.addEventListener('submit', e => {
  e.preventDefault();
  busy(e.submitter || $(form,'button[type=submit]'), () => fn(new FormData(form)));
});
async function busy(button, fn) {
  if (button?.disabled) return;
  if (button) { button.disabled = true; button.setAttribute('aria-busy','true'); }
  try { await fn(); }
  catch (e) { toast(e.message, 'error'); }
  finally { if (button) { button.disabled = false; button.removeAttribute('aria-busy'); } }
}
function action(root, selector, fn) {
  const btn = $(root, selector);
  if (btn) btn.onclick = () => busy(btn, fn);
}

function historyHtml() {
  const items = [...(state.history || [])].reverse();
  return `<h2>${icon('clock')}导入历史</h2>${items.length ?
    items.map(x => `<div class="obs-hitem">${icon('file')}<span>${esc(x.source)}</span><small>${count(x.rows)} 条　${esc(x.time || '')}</small></div>`).join('') :
    `<div class="obs-nohistory">${icon('file')} 暂无导入记录</div>`}`;
}
function quality(root, report) {
  const target = $(root, '.obs-quality');
  const sources = $(root,'[data-sources]');
  sources.hidden = true;
  const unknown = report.columns.filter(c=>!report.known.includes(c));
  const previous = state.dataset?.previous, revisionAtRender = state.revision;
  target.hidden = false;
  target.innerHTML = `<div class="obs-heading"><div><h2>数据检查</h2><p class="muted">${esc(report.source)}　${esc(report.method || '')}</p></div>
    <div class="row"><button data-new>继续导入</button><button class="primary" data-next>前往可视化分析</button></div></div>
    <div class="obs-metrics">${metric('观测记录',count(report.rows))}${metric('质量评分',report.score+'/100')}${metric('缺失率',report.missing+'%')}${metric('待核查项目',report.issues.length)}</div>
    ${report.issues.length?`<details open><summary>质控结果</summary>${list(report.issues.map(i=>`${i.field} · ${i.type}　${i.detail}`))}</details>`:''}
    <details><summary>字段识别　${report.known.length} / ${report.columns.length}</summary>
      <p>已识别　${esc(report.known.join('、') || '无')}</p><p>其他字段　${esc(unknown.join('、') || '无')}</p></details>
    <details open><summary>数据预览 · 前 ${report.preview.length} 条</summary>${table(report.preview)}</details>
    <div data-period></div><small class="muted" data-selected></small>
    ${state.dataset && !state.dataset.canRemember?'<small class="muted">此数据集占用内存较大，下次切换后无法撤销。请先下载或另存。</small>':''}
    <div class="row">${previous?'<button data-undo>恢复上次工作区数据</button>':''}<button data-ai>AI 读图解析</button>
    <button data-export>报告导出</button>${state.offline?'':'<button data-cloud>保存到云端</button>'}</div>`;
  const selected=$(target,'[data-selected]');
  let revision=0;
  async function recount(){
    const id=++revision;
    if(!state.dateRange && !state.obsStation){selected.textContent='';return;}
    selected.textContent='正在计算筛选范围…';
    try{
      const result=await request('quality',filter());
      if(id===revision)selected.textContent=`图表和导出将使用 ${count(result.rows)} 条记录，以上质控与预览对应完整数据集。`;
    }catch(e){if(id===revision)selected.textContent=e.message;}
  }
  periodBar(target,recount,false);
  recount();
  action(target, '[data-ai]', () => go('vision'));
  action(target, '[data-cloud]', () => go('cloud'));
  action(target, '[data-next]', () => go('charts'));
  action(target, '[data-export]', () => go('export'));
  action(target, '[data-undo]', async () => {
    if (!confirm(`恢复「${previous.source}」的 ${count(previous.rows)} 条记录？当前工作区将被替换，只能恢复一次，云端记录不变。`))return;
    const restored=await request('import',{kind:'undo',expectedRevision:revisionAtRender});
    await refresh();
    if (!root.isConnected)return;
    quality(root,restored);
    $(root,'.obs-history').innerHTML=historyHtml();
    toast(`已恢复 ${count(restored.rows)} 条记录`,'success');
  });
  action(target,'[data-new]',()=>{
    target.hidden=true;
    sources.hidden=false;
    $(root,'[data-review]').hidden=false;
    $(sources,'[aria-pressed=true]').focus();
  });
  const review=$(root,'[data-review]');
  review.hidden=true;
  action(root,'[data-review]',()=>{
    sources.hidden=true;
    review.hidden=true;
    target.hidden=false;
    $(target,'[data-next]').focus();
  });
}

export async function renderImport(root) {
  syncRevision();
  const methods = [['cloud','文件上传'],['pencil','手动录入'],['globe','在线数据'],['layers','ERA5']];
  root.innerHTML = `<div class="obs-page">${heading('数据导入', '选择数据来源，检查质量后进入分析。',
    `<div class="row obs-actions"><button hidden data-review>返回数据检查</button>
    <button class="obs-template" data-template>${icon('down')}下载模板</button></div>`)}
    <div class="panel obs-import-panel"><div data-sources><div class="obs-switch" role="group" aria-label="选择数据来源">${methods.map(([symbol,title],i)=>
      `<button data-input="${i}" aria-pressed="${!i}">${icon(symbol)}${title}</button>`).join('')}</div>
      ${methods.map((_,i)=>`<section class="obs-method" ${i?'hidden':''}></section>`).join('')}</div>
      <div class="obs-quality" hidden></div><div class="obs-history">${historyHtml()}</div>
    </div></div>`;
  action(root,'[data-template]',()=>save('template'));
  const panes = all(root,'.obs-method');
  const accept = async body => {
    if (state.dataset && !state.dataset.canRemember &&
        !confirm('当前数据较大，本次操作后无法恢复到当前版本。请先下载或另存。确认继续？')) {
      return false;
    }
    const report = await request('import',body);
    state.dateRange = null;
    await refresh();
    if (!root.isConnected) return;
    quality(root,report);
    $(root,'.obs-history').innerHTML = historyHtml();
    $(root,'.obs-quality').scrollIntoView({block:'start'});
    toast(`已导入 ${count(report.rows)} 条记录`,'success');
  };
  filePane(panes[0],accept);
  manualPane(panes[1],accept);
  onlinePane(panes[2],accept);
  all(root,'[data-input]').forEach((button,i) => action(root,`[data-input="${i}"]`,async()=>{
    all(root,'[data-input]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));
    panes.forEach((p,n)=>{p.hidden=n!==i;});
    if (i===3 && !panes[i].childElementCount) await eraPane(panes[i]);
  }));
  if (state.dataset) quality(root,await request('quality'));
}

function filePane(pane, accept) {
  pane.innerHTML = `<div class="obs-drop">${icon('cloud')}<strong>拖放文件到这里</strong>
    <span class="muted">CSV、TXT 或 XLSX · 单个文件不超过 20 MB</span>
    <button class="primary" data-choose>选择文件</button><input type="file" hidden accept=".csv,.txt,.xlsx" aria-label="上传观测文件"></div>
    <form hidden class="obs-file-form stack"><div class="row"><strong data-file></strong><button type="button" data-cancel>移除</button></div>
    <div class="grid"><label>时间识别<select name="mode"><option value="auto">自动识别</option><option value="custom">指定时间列</option><option value="sequence">使用序号时间轴（合成日期）</option></select></label>
    <label hidden>时间列名<input name="column" placeholder="填写原文件中的列名"></label></div>
    <small class="muted">日期与时刻分列时可用 date 和 time。北京时间可直接填入，UTC 时间请使用 time_utc 列名或带 Z 的时间戳。序号时间轴仅用于展示。</small>
    <div class="row"><button class="primary" type="submit">导入并检查</button><span class="muted">支持 CSV、TXT、XLSX。请保留原始站号与列名。</span></div></form>`;
  const area = $(pane,'.obs-drop'), input = $(pane,'[type=file]'), form = $(pane,'form');
  const {mode, column} = form.elements;
  let file;
  function select(next) {
    if (!next) return;
    if (!/\.(?:csv|txt|xlsx)$/i.test(next.name) || !next.size || next.size > 20*1024*1024) {
      toast('请选择不超过 20 MB 的 CSV、TXT 或 XLSX 文件。','error'); return;
    }
    file=next;
    $(form,'[data-file]').textContent = `${file.name} · ${count(Math.ceil(file.size/1024))} KB`;
    area.hidden = true;
    form.hidden = false;
  }
  $(pane,'[data-choose]').onclick = ()=>input.click();
  input.onchange = ()=>select(input.files[0]);
  area.ondragover = e=>{ e.preventDefault(); area.classList.add('is-over'); };
  area.ondragleave = ()=>area.classList.remove('is-over');
  area.ondrop = e=>{ e.preventDefault(); area.classList.remove('is-over'); select(e.dataTransfer.files[0]); };
  mode.onchange = ()=>{column.parentElement.hidden=mode.value!=='custom';column.required=mode.value==='custom';};
  function reset() {
    file=null; input.value=''; area.hidden=false; form.reset(); mode.onchange(); form.hidden=true;
  }
  $(form,'[data-cancel]').onclick=reset;
  submit(form,async()=>{
    const data = new FormData();
    data.set('file',file);
    data.set('column',mode.value==='sequence'?'__sequence__':mode.value==='custom'?column.value.trim():'');
    if(await accept(data)===false)return;
    reset();
  });
}

function confirmMerge(pane, preview) {
  const dialog = document.createElement('dialog');
  dialog.className = 'obs-merge';
  dialog.setAttribute('aria-labelledby','merge-title');
  dialog.innerHTML = `<form method="dialog" class="stack">
    <h2 id="merge-title">核对追加结果</h2>
    <p>原有 <strong>${count(preview.before)}</strong> 条，本次提交 <strong>${count(preview.submitted)}</strong> 条。
      合并后共 <strong>${count(preview.after)}</strong> 条。</p>
    <div class="obs-metrics">${metric('新增',count(preview.added))}${metric('更新',count(preview.replaced))}${metric('原样保留',count(preview.unchanged))}</div>
    ${preview.duplicates?`<p class="obs-warning">本批存在 ${count(preview.duplicates)} 条重复记录，将按站点和时间合并。</p>`:''}
    <small class="muted">同一站点、同一时刻只更新本次填写的字段。没有时间的原记录保留。</small>
    <div class="row"><button value="cancel" autofocus>返回检查</button><button class="primary" value="confirm">确认追加</button></div>
  </form>`;
  pane.append(dialog);
  return new Promise(resolve => {
    function cancel() { if(dialog.open)dialog.close('cancel'); }
    window.addEventListener('hashchange',cancel,{once:true});
    dialog.onclose = () => {
      window.removeEventListener('hashchange',cancel);
      dialog.remove();
      resolve(dialog.returnValue==='confirm' && pane.isConnected);
    };
    dialog.showModal();
  });
}

function manualPane(pane, accept) {
  const fields = {temperature:'气温 (℃)',pressure:'气压 (hPa)',humidity:'相对湿度 (%)',wind_speed:'风速 (m/s)',wind_direction:'风向 (°)',cloud_cover:'总云量 (0–10)',visibility:'能见度 (km)',precipitation:'降水量 (mm)',weather_code:'天气码 (WMO)'};
  const maxima = {humidity:100,wind_direction:360,cloud_cover:10,weather_code:99};
  let rows=draftRows;
  pane.innerHTML=`<form class="stack"><div class="grid"><label>观测时间（北京时间）<input name="timestamp" type="datetime-local" step="1" required></label>
    <label>站点 ID<input name="station_id" maxlength="80" placeholder="如 001"></label>
    ${Object.entries(fields).map(([k,label])=>`<label>${label}<input name="${k}" type="number" step="${k==='weather_code'?1:'any'}" ${maxima[k]?`min="0" max="${maxima[k]}"`:''}></label>`).join('')}</div>
    <div class="row"><button type="submit">添加记录</button><button type="button" data-clear>清空手动记录</button></div></form>
    <div data-draft></div><div class="row"><label class="obs-check"><input type="checkbox" name="append" checked>追加到当前数据集，提交前核对新增与更新数量</label>
    <button class="primary" data-use disabled>导入并检查</button></div>`;
  const form=$(pane,'form'), use=$(pane,'[data-use]');
  function render() {
    use.disabled = rows.length===0;
    const draft=$(pane,'[data-draft]');
    if(!rows.length){draft.replaceChildren();return;}
    const keys=[...new Set(rows.flatMap(row=>Object.keys(row)))];
    const pageSize=50;
    function show(offset) {
      const sample=rows.slice(offset,offset+pageSize).map(row=>Object.fromEntries(keys.map(key=>[key,row[key]])));
      draft.innerHTML=`<div class="row"><span>待导入 ${rows.length} 条 · 第 ${offset+1}–${offset+sample.length} 条</span>
        <button data-prev ${!offset?'disabled':''}>上一页</button><button data-more ${offset+pageSize>=rows.length?'disabled':''}>下一页</button></div>${table(sample)}`;
      $(draft,'[data-prev]').onclick=()=>show(offset-pageSize);
      $(draft,'[data-more]').onclick=()=>show(offset+pageSize);
    }
    show(Math.floor((rows.length-1)/pageSize)*pageSize);
  }
  submit(form, data=>{
    rows.push(Object.fromEntries([...data].filter(([,v])=>v!=='')));
    draftRows=rows;
    form.elements.timestamp.value='';
    render();
  });
  render();
  $(pane,'[data-clear]').onclick=()=>{draftRows=rows=[];render();};
  use.onclick=async()=>{
    if (!rows.length || use.disabled) return;
    use.disabled=true;
    const controls=[...form.elements, $(pane,'[name=append]')];
    const body={kind:'manual',rows:rows.slice(),append:$(pane,'[name=append]').checked};
    controls.forEach(el=>{el.disabled=true;});
    try {
      if(body.append && state.dataset) {
        const preview=await request('import',{...body,preview:true});
        if(!pane.isConnected || !await confirmMerge(pane,preview))return;
        body.expectedRevision=preview.revision;
      }
      if(await accept(body)===false)return;
      draftRows=rows=[];
    } catch(e) { toast(e.message,'error'); }
    finally { controls.forEach(el=>{el.disabled=false;}); render(); }
  };
}

function onlinePane(pane,accept) {
  const day = offset=>new Date(Date.now()+8*3600000-offset*86400000).toISOString().slice(0,10);
  pane.innerHTML = `<form class="stack"><div class="grid">
    <label>数据类型<select name="kind"><option value="weather">逐小时气象</option><option value="air">逐小时空气质量</option><option value="both">气象与空气质量合并</option></select></label>
    <label>纬度<input name="lat" type="number" min="-90" max="90" step="any" value="39.94" required></label>
    <label>经度<input name="lon" type="number" min="-180" max="180" step="any" value="116.85" required></label>
    <label>起始日期<input name="start" type="date" value="${day(7)}" required></label>
    <label>结束日期<input name="end" type="date" value="${day(1)}" required></label>
    </div><p class="muted">Open-Meteo · 北京时间。合并时按同一地点和时刻匹配，分别占用一次请求额度。${state.offline?'当前离线，登录并连接数据库后可用。':''}</p>
    <div><button type="submit" class="primary" ${state.offline?'disabled':''}>获取并检查</button></div></form>`;
  submit($(pane,'form'),data=>accept(Object.fromEntries(data)));
}

async function eraPane(pane) {
  const catalog = await request('era5');
  const choices = list => options(Object.fromEntries(list.map(k=>[k,k])));
  pane.innerHTML=`<form class="stack era-form">
    <div class="grid">
      <label>数据产品<select name="product">${choices(Object.keys(catalog.products))}</select></label>
      <label>常用组合<select name="preset"><option value="">手动选择</option>${choices(Object.keys(catalog.presets))}</select></label>
    </div>
    <div data-product class="era-product"></div>
    <div class="era-period" data-periods></div>
    <div class="era-catalog">
      <div class="era-tools">
        <h2>变量选择 <span data-picked aria-live="polite"></span></h2>
        <input type="search" data-search aria-label="搜索变量" placeholder="搜索中文名、API 名、短名或参数号">
        <select data-group aria-label="变量分组"></select>
        <button type="button" data-only aria-pressed="false">仅看已选</button>
        <button type="button" data-all>全选当前</button>
        <button type="button" data-clear>清空已选</button>
      </div>
      <div class="era-browser">
        <div class="era-groups" data-groups role="group" aria-label="变量分组筛选"></div>
        <div class="era-results" data-vars role="group" aria-label="可选变量"></div>
      </div>
      <div class="era-info muted"><span data-detail></span> <span data-info></span></div>
    </div>
    <div data-exclusions></div>
    <div class="obs-metrics era-area">${['北界','西界','南界','东界'].map((v,i)=>`<label>${v}<input type="number" name="area" value="${[41,115,39,118][i]}" step="any" min="-${i%2?180:90}" max="${i%2?180:90}" required></label>`).join('')}</div>
    <div class="row era-actions"><button type="submit">核对请求参数</button>
      <button type="button" class="primary" data-zip disabled>下载 ERA5 脚本包</button>
      <span class="era-guide-links" role="group" aria-label="ERA5 下载手册">
        <a href="web/era5-guide.html" target="_blank" rel="noopener noreferrer" aria-label="在线阅读手册（新标签页）">${icon('book')}在线阅读手册</a>
        <a href="web/era5-guide.pdf" download="ERA5数据下载上手手册.pdf" aria-label="下载 PDF 手册">${icon('down')}下载 PDF</a>
      </span>
      <span data-count class="muted" role="status"></span>
    </div>
    <p class="muted">解压脚本包后，在电脑上运行脚本即可从 CDS 下载数据。首次使用可跟着手册试做南昌示例。</p>
    <div data-estimate hidden></div>
    <details><summary>如何在本地获取 ERA5 数据</summary><ol>
      <li>登录 <a href="https://cds.climate.copernicus.eu/how-to-api" target="_blank" rel="noreferrer">Copernicus CDS</a>，到所选产品的下载页手工接受许可。</li>
      <li>将个人访问令牌写入本机用户目录的 <code>.cdsapirc</code>，格式见包内示例。无需向网站提交密钥。</li>
      <li>解压后在该目录打开终端，先执行 <code>python -m pip install -r requirements.txt</code>，再执行 <code>python era5_download.py</code>。同一账号一次运行一个脚本，排队期间请勿重复提交。</li>
      <li>原始网格保存在 NetCDF。时间序列 CSV 取区域内有效格点的算术平均，时间以 Z 标记 UTC，回导后显示北京时间。各气压层用不同站号区分，回导后可按站号筛选。</li>
      <li>时次按 UTC 选择，北京时间比 UTC 快 8 小时，跨日时需相应调整日期。近期数据可能在 2–3 个月后修订。</li>
    </ol></details></form>`;
  const form = $(pane,'form'), {preset,product} = form.elements;
  const periods = $(form,'[data-periods]'), results = $(form,'[data-vars]');
  const groups = $(form,'[data-groups]'), groupSelect = $(form,'[data-group]');
  const search = $(form,'[data-search]'), only = $(form,'[data-only]');
  const estimate = $(form,'[data-estimate]'), zip = $(form,'[data-zip]'), summary = $(form,'[data-count]');
  let meta, checked, variables=[], onlyPicked=false, group='', revision=0;
  const getValues = key => all(periods,`input[name="${key}"]:checked`).map(el=>el.value);
  const byHour = () => $(periods,'[name=average]')?.value==='hour';
  function invalidate(){
    revision++;
    checked=null;
    zip.disabled=true;
    summary.textContent='';
    estimate.hidden=true;
    estimate.replaceChildren();
  }

  // 原生复选框可在触屏和键盘上直接多选。折叠时显示当前请求的实际选择。
  function picker(key,label,items,initial,actions=[]){
    const selected = new Set(initial.map(String));
    return `<details class="era-picker" data-picker="${key}">
      <summary><span>${label}</span><strong></strong></summary>
      <div class="era-menu">
        <div class="row">${[['all','全选'],...actions,['none','清空']].map(([id,title])=>`<button type="button" data-set="${id}">${title}</button>`).join('')}</div>
        <div class="era-choices">${items.map(n=>`<label class="obs-check"><input type="checkbox" name="${key}" value="${n}" ${selected.has(String(n))?'checked':''}><span>${n}${key==='months'?' 月':''}</span></label>`).join('')}</div>
        <div class="row"><small data-choice-count></small><button type="button" data-close>完成</button></div>
      </div></details>`;
  }
  function updatePeriod(){
    const monthly = meta.type==='monthly';
    const hours = $(periods,'[data-picker=times]');
    hours.hidden=monthly && !byHour();
    all(hours,'input').forEach(el=>el.disabled=hours.hidden);
    for (const item of all(periods,'[data-picker]')){
      const key=item.dataset.picker, selected=getValues(key);
      const total=all(item,'input').length;
      const full={years:'全部年份',months:'全年',days:'整月有效日期',times:'全天 24 个整点',levels:'全部 37 层'};
      const unit={years:'年',months:'个月',days:'天',times:'个时次',levels:'层'};
      const list=selected.map(x=>key==='months'?x+' 月':x).join('、');
      const short=selected.length===total?full[key]:selected.length>3?`已选 ${selected.length} ${unit[key]}`:list;
      const text=$(item,'strong');
      text.textContent=short || '请选择';
      text.title=list;
      $(item,'[data-choice-count]').textContent=`已选 ${selected.length} / ${total}${key==='days'?' · 自动跳过无效日期':''}`;
    }
    updateUnits();
  }
  function timeControls(){
    const previous=key=>getValues(key);
    const years=previous('years').filter(y=>meta.years.includes(Number(y)));
    const keep=(key,original)=>previous(key).length?previous(key):original;
    periods.innerHTML=picker('years','年份',[...meta.years].reverse(),years.length?years:[meta.years.at(-2)])+
      picker('months','月份',Array.from({length:12},(_,i)=>i+1),keep('months',[1]),[['summer','6–8 月']])+
      (meta.allow_day?picker('days','日期（月内）',catalog.days,keep('days',catalog.days)):
       '<label>月均方式<select name="average"><option value="month">整月平均 · 00 UTC</option><option value="hour">按 UTC 时次分别平均</option></select></label>')+
      picker('times','时次（UTC）',catalog.times,keep('times',catalog.times),[['3','每 3 小时'],['6','每 6 小时'],['12','00 / 12']])+
      (meta.type==='pressure'?picker('levels','气压层（hPa）',[...catalog.levels].reverse(),keep('levels',['850','500']),[['common','常用层']]):'');
    all(periods,'details').forEach(el=>el.addEventListener('toggle',()=>{
      if(el.open)all(periods,'details[open]').forEach(other=>{if(other!==el)other.open=false;});
    }));
    updatePeriod();
  }
  periods.onclick=event=>{
    const button=event.target.closest('button');
    if(!button)return;
    const box=button.closest('details'), mode=button.dataset.set;
    if(!mode){box.open=false;$(box,'summary').focus();return;}
    for(const input of all(box,'input')){
      const value=input.value;
      input.checked=mode==='all' || (mode==='summer' && ['6','7','8'].includes(value)) ||
        (mode==='common' && ['1000','925','850','700','500','300','200'].includes(value)) ||
        (['3','6','12'].includes(mode) && parseInt(value,10)%Number(mode)===0);
    }
    invalidate();
    updatePeriod();
  };
  form.addEventListener('pointerdown',event=>{
    for(const box of all(periods,'details[open]'))if(!box.contains(event.target))box.open=false;
  });
  form.onkeydown=event=>{
    if(event.key==='Escape')for(const box of all(periods,'details[open]')){box.open=false;$(box,'summary').focus();}
    if(event.target===search && event.key==='Enter')event.preventDefault();
  };

  function unitLabel(info){
    const daily=meta.type==='monthly' && !byHour() && info.accumulated?'/日':'';
    const result={K2C:'℃',M2MM:'mm',PA2HPA:'hPa',GEOPOT2HEIGHT:'m',FRAC2PCT:'%',FRAC2TENTHS:'十分量'}[info.scale];
    return info.unit+daily+(result?' → '+result+daily:'');
  }
  function updateUnits(){
    for(const {info,box} of variables)if(info.accumulated)$(box,'.era-unit').textContent=unitLabel(info);
  }
  const describe=info=>[info.field_type,info.accumulated?'累计量':'',info.grib2?'GRIB2 存档':'',info.note,catalog.scales[info.scale]]
    .filter((s,i,arr)=>s && arr.indexOf(s)===i).join(' · ');
  function showDetail(input){
    const info=meta.variables[input?.value];
    const text=info && [info.label,'参数号 '+info.param_id,describe(info)].filter(Boolean).join(' · ');
    const hint=meta.allow_day?'自动跳过无效日期。':'';
    $(form,'[data-detail]').textContent=text || ($(form,'[data-info]').textContent?'':hint+'北京时间比 UTC 快 8 小时。箭头表示 CSV 的单位换算。');
  }
  results.onfocusin=event=>showDetail(event.target);
  const normal=s=>s.toLowerCase().replace(/[\s_·-]+/g,'');
  function filterVariables(reset=false){
    const query=normal(search.value.trim());
    const selected=variables.filter(v=>v.input.checked);
    const totals=new Map();
    let visible=0, unpicked=0, lastMatch;
    for (const v of variables){
      const match=(!onlyPicked || v.input.checked) && v.key.includes(query);
      if(match){
        totals.set('',(totals.get('')||0)+1);
        totals.set(v.info.group,(totals.get(v.info.group)||0)+1);
      }
      v.box.hidden=!match || (group!=='' && v.info.group!==group);
      if(!v.box.hidden){visible++;lastMatch=v.input;if(!v.input.checked)unpicked++;}
    }
    for (const btn of all(groups,'button')){
      $(btn,'span').textContent=totals.get(btn.dataset.topic)||0;
      btn.setAttribute('aria-pressed',String(btn.dataset.topic===group));
    }
    groupSelect.value=group;
    only.setAttribute('aria-pressed',String(onlyPicked));
    $(form,'[data-picked]').textContent=`已选 ${selected.length} / ${variables.length}${query||group||onlyPicked?' · 当前 '+visible:''}`;
    $(form,'[data-all]').disabled=!unpicked;
    $(form,'[data-clear]').disabled=!selected.length;
    $(results,'[data-empty]').hidden=visible>0;
    if(reset)results.scrollTop=0;
    const hasFixed=selected.some(v=>v.info.invariant);
    const fixedOnly=hasFixed && selected.every(v=>v.info.invariant);
    periods.hidden=fixedOnly;
    const area=$(form,'.era-area');
    area.hidden=fixedOnly;
    all(area,'input').forEach(el=>el.disabled=fixedOnly);
    const notes=[];
    if(hasFixed)notes.push('固定场单独下载全球 NetCDF，每项可能达数十 MB，不使用日期和区域。');
    if(selected.some(v=>['evabs','evaow','evavt'].includes(v.info.short)))notes.push('ECMWF 已记录蒸散分量数值错配，请核对产品文档。');
    const fields=new Set(selected.map(v=>v.info.short));
    const windPairs=['10','100'].filter(h=>fields.has('u'+h) && fields.has('v'+h)).length;
    if(selected.length+2*windPairs+1>200)notes.push('CSV 超过网站回导的 200 列上限。脚本会保留完整表，并另存可逐份查看的分列表。');
    $(form,'[data-info]').textContent=notes.join(' ');
    showDetail(visible===1?lastMatch:$(results,'.era-var:not([hidden]) input:focus'));
  }

  function setProduct(picks){
    invalidate();
    meta=catalog.products[product.value];
    group=''; search.value=''; onlyPicked=false;
    const latest=meta.type==='monthly'?meta.latest.slice(0,7):meta.latest;
    $(form,'[data-product]').innerHTML=`<div><strong>${Object.keys(meta.variables).length} 个变量</strong>
      <span>${esc(meta.resolution)}</span><span>${meta.start_year} 年起 · 预计可用至 ${esc(latest)}</span>
      <span>每批最多 ${count(meta.field_limit)} 个字段</span>
      <a target="_blank" rel="noreferrer" href="${esc(meta.url)}">CDS 产品页 ↗</a></div>
      <p class="muted">${esc(meta.notes)} <small>${esc(meta.dataset)}</small></p>`;
    const selected=new Set(picks || (meta.type==='pressure'?
      ['geopotential','temperature','u_component_of_wind','v_component_of_wind']:
      ['2m_temperature','2m_dewpoint_temperature','10m_u_component_of_wind','10m_v_component_of_wind','surface_pressure']));
    const entries=Object.entries(meta.variables).sort(([,a],[,b])=>Number(a.invariant)-Number(b.invariant));
    const topics=['',...catalog.groups.filter(g=>entries.some(([,v])=>v.group===g))];
    groups.innerHTML=topics.map(g=>`<button type="button" data-topic="${esc(g)}">${esc(g||'全部变量')}<span></span></button>`).join('');
    groupSelect.innerHTML=options(Object.fromEntries(topics.map(g=>[g,g||'全部变量'])));
    results.innerHTML=entries.map(([id,v])=>{
      const desc=describe(v);
      return `<label class="obs-check era-var" title="${esc(desc||v.label)}">
        <input type="checkbox" name="variables" value="${esc(id)}" ${selected.has(id)?'checked':''}>
        <span><b>${esc(v.label)} <span class="era-unit">${esc(unitLabel(v))}</span></b>
        <small>${esc(id).replaceAll('_','_<wbr>')} · <strong>${esc(v.short)}</strong>${v.nc_name && v.nc_name!==v.short?' · NetCDF '+esc(v.nc_name):''}</small>
        ${v.invariant?'<em>全球固定场</em>':v.wave?'<em>海浪 · 0.5°</em>':''}</span>
      </label>`;
    }).join('')+`<p class="era-empty" data-empty hidden>没有符合条件的变量。<button type="button" data-reset>查看全部变量</button></p>`;
    variables=all(results,'input').map(input=>{
      const info=meta.variables[input.value];
      const extra=input.value.startsWith('volumetric_soil_water')?'土壤湿度 土壤水分 土壤含水量':'';
      const key=normal([info.label,input.value,info.short,info.nc_name,info.group,info.param_id,info.field_type,
        info.accumulated?'累计量':'',extra].join('|'));
      return {input,info,box:input.closest('label'),key};
    });
    $(results,'[data-reset]').onclick=()=>{search.value='';onlyPicked=false;group='';filterVariables(true);};
    const unsupported=Object.values(meta.unsupported||{});
    $(form,'[data-exclusions]').innerHTML=unsupported.length?
      `<details><summary>本产品未提供的变量</summary>${unsupported.map(item=>`<p>${esc(item.label)} · ${esc(item.reason)} ${catalog.products[item.switch_to]?`<button type="button" data-switch="${esc(item.switch_to)}">切换产品</button>`:''}</p>`).join('')}</details>`:'';
    all(form,'[data-switch]').forEach(btn=>btn.onclick=()=>{product.value=btn.dataset.switch;product.onchange();});
    timeControls();
    filterVariables(true);
  }
  product.onchange=()=>{preset.value='';setProduct();};
  preset.onchange=()=>{
    const picked=catalog.presets[preset.value];
    if(picked){product.value=picked.product;setProduct(picked.variables);}
  };
  search.oninput=()=>{group='';filterVariables(true);};
  groupSelect.onchange=()=>{group=groupSelect.value;filterVariables(true);};
  groups.onclick=event=>{
    const btn=event.target.closest('button');
    if(btn){group=btn.dataset.topic;filterVariables(true);}
  };
  only.onclick=()=>{onlyPicked=!onlyPicked;group='';search.value='';filterVariables(true);};
  function editPicks(allVisible){
    for(const v of variables)if(!allVisible||!v.box.hidden)v.input.checked=allVisible;
    preset.value='';
    if(!allVisible)onlyPicked=false;
    invalidate();
    filterVariables();
  }
  $(form,'[data-all]').onclick=()=>editPicks(true);
  $(form,'[data-clear]').onclick=()=>editPicks(false);
  form.oninput=event=>{
    if(event.target===search || event.target===groupSelect)return;
    invalidate();
    if(event.target.name==='variables'){
      preset.value='';
      filterVariables();
    }
    if(periods.contains(event.target))updatePeriod();
  };
  setProduct();
  submit(form,async fd=>{
    invalidate();
    const id=revision;
    const draft=Object.fromEntries(['years','months','days','times','levels','variables','area'].map(k=>[k,fd.getAll(k)]));
    draft.product=product.value;
    draft.byHour=byHour();
    const result=await request('era5',draft);
    if(id!==revision)return;
    checked=draft;
    zip.disabled=false;
    summary.textContent=`共 ${count(result.count)} 个字段 · ${count(result.batches)} 批${result.batches>1?' · 最大单批 '+count(result.largest)+' 个字段':''}`;
    estimate.hidden=false;
    estimate.innerHTML=`${result.warnings.map(line=>`<p>${esc(line)}</p>`).join('')}
      <details><summary>CDS 参数清单${result.batches>1?'（第一批）':''}</summary><pre>${esc(result.preview)}</pre></details>
      ${result.batches>1?`<details><summary>查看全部选择</summary><pre>${esc(result.selection)}</pre></details>`:''}`;
  });
  zip.onclick=async()=>{
    if(!checked)return;
    await busy(zip,()=>save('era5',{...checked,zip:true}));
    zip.disabled=!checked;
  };
}

function periodBar(root,onChange,allowCsv=true) {
  const box=$(root,'[data-period]'), ds=state.dataset;
  if (!ds) return;
  const [from,to]=state.dateRange || [ds.start,ds.end];
  box.innerHTML=`<div class="row obs-period"><div><small class="muted">当前数据集</small><strong>${esc(ds.source)}</strong></div>
    ${ds.start&&ds.end?`<label>起始日期<input type="date" min="${esc(ds.start)}" max="${esc(ds.end)}" value="${esc(from)}" name="start"></label>
    <label>结束日期<input type="date" min="${esc(ds.start)}" max="${esc(ds.end)}" value="${esc(to)}" name="end"></label>
    <button data-reset>全部时段</button>`:''}
    ${ds.columns.includes('station_id')?`<label>站号（可选）<input name="focus" value="${esc(state.obsStation||'')}" placeholder="全部站点" maxlength="160"></label>`:''}
    ${allowCsv?`<button data-csv>${icon('down')}导出当前范围</button>`:''}</div>
    ${ds.missingTime?`<small class="muted">数据集中有 ${count(ds.missingTime)} 条记录缺少有效时间。选择日期区间会将它们排除，点“全部时段”可重新纳入。</small>`:''}`;
  const summary=box.closest('.obs-range')?.querySelector('summary');
  if(summary) summary.textContent=rangeTitle();
  const changed=async()=>{
    if(summary) summary.textContent=rangeTitle();
    await onChange();
  };
  function rangeTitle(){
    const dates=state.dateRange || (ds.start&&ds.end ? [ds.start,ds.end] : []);
    return ['筛选范围',ds.missingTime&&!state.dateRange?'全部时段（含无时间记录）':dates.join(' 至 '),state.obsStation||''].filter(Boolean).join(' · ');
  }
  const focus=$(box,'[name=focus]');
  if(focus) focus.onchange=()=>busy(null,async()=>{state.obsStation=focus.value.trim();await changed();});
  if(ds.start && ds.end) {
    const [a,b]=all(box,'input');
    const apply=async()=>{
      if(!a.value || !b.value || !a.checkValidity() || !b.checkValidity() || a.value>b.value) {
        toast('请选择有效的起止日期，当前仍保留上一次完整范围。','error');return;
      }
      state.dateRange=[a.value,b.value];
      await changed();
    };
    a.onchange=b.onchange=()=>busy(null,apply);
    action(box,'[data-reset]',async()=>{a.value=ds.start;b.value=ds.end;state.dateRange=null;await changed();});
  }
  action(box,'[data-csv]',()=>save('export',{action:'observations',...filter()}));
}

async function thresholdForm(container,redraw) {
  const groups={high_temp:'高温 (℃)',gale:'大风 (m/s)',fog:'大雾 (m)',rainstorm:'暴雨 (mm)',frost:'霜冻 (℃)',haze:'霾 (m)',thunder:'雷电窗口 (h)'};
  const data=await request('thresholds');
  container.innerHTML=`<form class="stack"><div class="grid">${Object.entries(data).map(([group,levels])=>`<fieldset><legend>${groups[group]}</legend>${Object.entries(levels).map(([k,v])=>{
    const text=group==='rainstorm'?k+' '+({蓝色:'12 h',黄色:'6 h',橙色:'3 h',红色:'3 h'})[k]:k==='hours'?'最近小时数':k;
    return `<label class="obs-threshold">${text}<input required type="number" name="${esc(group+'_'+k)}" step="${group==='thunder'?'1':'any'}" value="${esc(v)}"></label>`;
  }).join('')}</fieldset>`).join('')}</div>
    <div class="row"><button class="primary" type="submit">应用阈值</button><button data-defaults type="button">恢复默认值</button>
    <small class="muted">设置仅用于本次会话的分析和报告。</small></div></form>`;
  async function update(values){
    await request('thresholds',values);
    await thresholdForm(container,redraw);
    await redraw();
  }
  submit($(container,'form'),fd=>{
    const next={};
    for(const [group,levels] of Object.entries(data)){
      next[group]=Object.fromEntries(Object.keys(levels).map(k=>[k,fd.get(group+'_'+k)]));
    }
    return update(next);
  });
  action(container,'[data-defaults]',()=>update({}));
}

function alerts(data) {
  if(!data) return '';
  return `<section class="panel"><div class="obs-heading"><h2>观测时段事件回顾</h2><span>质量评分 ${esc(data.score)} / 100</span></div>
    <p class="muted">按所选时段内各站最后一条有效观测的时刻回溯。仅供复盘，当前风险请查阅当地气象部门发布的信息。</p>
    ${data.warnings.length?data.warnings.map(w=>`<div class="obs-warning"><strong>${esc(w.type)} · ${esc(w.level)}</strong>　${esc(w.detail)}</div>`).join(''):
      `<p class="muted">${data.status==='unavailable'?'资料不适用于地面事件判定，未进行检测。':data.status==='complete'?'当前范围没有匹配的观测事件。':'当前可判定的项目中没有匹配的观测事件。'}</p>`}
    ${data.notes.length?`<details ${data.status==='unavailable'?'open':''}><summary>数据质量与检测范围</summary>${list(data.notes)}</details>`:''}
    ${data.public.length?`<details><summary>观测期公众影响</summary>${list(data.public)}</details>`:''}
    ${data.agriculture.length?`<details><summary>观测期农业影响</summary>${list(data.agriculture)}</details>`:''}</section>`;
}

function chartSettings(host, mode, output, params, redraw) {
  const fields=output.fields, keys=Object.keys(fields);
  const field=(name,title,choices,selected)=>`<label>${title}<select name="${name}">${options(choices,selected)}</select></label>`;
  let html='';
  if (mode==='relation')html=field('field','单要素时间序列',fields,params.field);
  if (mode==='hist')html=`<div class="row">${keys.map(k=>check('fields',k,fields[k],(params.fields||keys.slice(0,1)).includes(k))).join('')}</div>`;
  if (mode==='dual'){
    const choices={'':'无（单轴）',...fields};
    html=field('left','左轴要素',choices,'left' in params?params.left||'':keys[0])+
      field('right','右轴要素',choices,'right' in params?params.right||'':keys[1]||'')+
      field('agg','时间聚合',{'':'原始时次','3h':'3 小时','6h':'6 小时','12h':'12 小时','1D':'日尺度'},params.agg||'');
    if(output.dualStations) html+=field('station','站点',
      {'':'全部站点（分别聚合）',...Object.fromEntries(output.dualStations.map(s=>[s,s]))},params.station||'');
  }
  if(mode==='stats' && output.stations) {
    html=field('field','多站点对比要素',fields,params.field)+
      `<details open><summary>选择比较站点</summary><div class="row"><button type="button" data-pick="all">全选</button>
      <button type="button" data-pick="none">清空</button><button type="button" data-pick="invert">反选</button></div>
      <div class="obs-stations">${output.stations.map(s=>check('stations',s,s,output.selected.includes(s))).join('')}</div></details>`;
  }
  host.hidden=!html || !keys.length;
  if(host.hidden)return;
  host.innerHTML=`<form class="row">${html}<button type="submit">更新图表</button></form>`;
  all(host,'[data-pick]').forEach(btn=>btn.onclick=()=>all(host,'[name=stations]').forEach(x=>{
    x.checked=btn.dataset.pick==='all' || (btn.dataset.pick==='invert'&&!x.checked);
  }));
  submit($(host,'form'),fd=>{
    const data=Object.fromEntries(fd);
    if(mode==='hist')data.fields=fd.getAll('fields');
    if(mode==='stats')data.stations=fd.getAll('stations');
    if(mode==='dual')for(const k of ['left','right','agg']) data[k] ||= null;
    return redraw(data);
  });
}

const rangePanel='<details class="panel obs-range"><summary>筛选范围</summary><div data-period></div></details>';

// Plotly mutates its input. Keep the server layout so a viewport change can restore it
// without fetching data again or losing the current station and date filters.
const dashboards=new WeakMap();
function drawDashboard(element,source){
  const stacked=element.clientWidth<660;
  dashboards.set(element,{source,stacked});
  const figure=JSON.parse(source);
  adaptDashboard(figure,stacked);
  return plot(element,figure);
}
window.addEventListener('resize',()=>{
  for(const element of document.querySelectorAll('.obs-plot')){
    const previous=dashboards.get(element);
    if(previous && previous.stacked!==(element.clientWidth<660)){
      drawDashboard(element,previous.source).catch(err=>toast(err.message,'error'));
    }
  }
});

function adaptDashboard({layout},stacked) {
  if (!layout.xaxis4 || !layout.yaxis4) return;
  for(let i=0;i<4;i++){
    Object.assign(layout['xaxis'+(i?i+1:'')],{tickangle:0,nticks:5});
  }
  if (!stacked) return;
  layout.height=1000;
  layout.margin={l:45,r:12,t:78,b:72};
  for(let i=0;i<4;i++){
    const suffix=i?i+1:'', top=1-i*.27;
    const x=layout['xaxis'+suffix], y=layout['yaxis'+suffix];
    Object.assign(x,{domain:[0,1],nticks:4,tickangle:0,title:{text:''}});
    y.domain=[top-.19,top];
    if(layout.annotations?.[i]) Object.assign(layout.annotations[i],{x:.5,y:top+.01});
  }
}

export async function renderCharts(root) {
  syncRevision();
  const titles={dashboard:'综合看板',wind:'风场分析',relation:'要素关系',stats:'统计摘要',hist:'要素分布',air:'空气质量',dual:'时序双要素'};
  root.innerHTML=`<div class="obs-page obs-charts stack"><div class="obs-options">
    <h1>可视化分析</h1>
    ${state.dataset?rangePanel:''}<details class="panel"><summary>预警阈值设置</summary><div data-threshold></div></details></div>
    ${state.dataset?`<div class="tabs obs-modes">${Object.entries(titles).map(([key,title])=>`<button data-mode="${key}">${title}</button>`).join('')}</div>
    <div class="panel" data-controls hidden></div><div class="stack" data-plots></div>`:
    '<div class="panel empty">导入一份观测数据后即可查看图表。<button class="primary" data-import>前往导入</button></div>'}</div>`;
  action(root,'[data-import]',()=>go('import'));
  let mode=lastMode, params={}, version=0;
  const draw=async(next=params)=>{
    if(!state.dataset)return;
    const id=++version, area=$(root,'[data-plots]'), settings=$(root,'[data-controls]');
    all(root,'[data-mode]').forEach(b=>{
      b.classList.toggle('active',b.dataset.mode===mode);
      b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
    });
    if(window.Plotly)all(area,'.js-plotly-plot').forEach(el=>window.Plotly.purge(el));
    area.innerHTML='<p class="muted">正在计算…</p>';
    try {
      const output=await request('charts',{mode,...next,...filter(),dark:document.documentElement.dataset.theme==='dark'});
      if(id!==version || !root.isConnected)return;
      params=next;
      chartSettings(settings,mode,output,params,draw);
      area.innerHTML=`${output.figures.map(()=>'<div class="panel obs-plot"></div>').join('')}
        <p class="muted">当前 ${count(output.rows)} / ${count(state.dataset.rows)} 条记录 · 图表与报告共用筛选范围。图表可能抽稀，统计使用有效样本，CSV 保留筛选范围内的原值。</p>
        ${output.tables.map(t=>`<section class="panel"><h2>${esc(t.title)}</h2>${table(t.data,500)}</section>`).join('')}
        ${!output.figures.length&&!output.tables.length&&!output.notes.length?'<p class="empty">当前范围缺少此图所需的有效要素。</p>':''}
        ${output.notes.length?`<div class="muted">${list(output.notes)}</div>`:''}
        ${alerts(output.analysis)}`;
      for(const [index,element] of all(area,'.obs-plot').entries()){
        if(id!==version || !root.isConnected)return;
        const figure=output.figures[index];
        if(mode==='dashboard')await drawDashboard(element,JSON.stringify(figure));
        else await plot(element,figure);
      }
    } catch (err) {
      if(id===version)area.innerHTML=`<p class="error">${esc(err.message)}</p>`;
    }
  };
  all(root,'[data-mode]').forEach(btn=>btn.onclick=()=>{lastMode=mode=btn.dataset.mode;$(root,'[data-controls]').hidden=true;draw({});});
  if(state.dataset)periodBar(root,()=>draw({}));
  await Promise.all([thresholdForm($(root,'[data-threshold]'),draw),draw()]);
}

export async function renderExport(root) {
  syncRevision();
  root.innerHTML=`<div class="obs-page stack">${heading('报告导出','选择报告风格，核对内容，再下载 Word 文档与数据。')}
    ${state.dataset?rangePanel:''}
    <div class="obs-export"><section class="panel stack"><h2>导出设置</h2>
      <label>报告风格<select name="style"><option value="professional">专业版</option><option value="plain">通俗版</option></select></label>
      <div data-contents></div><button class="primary" disabled data-word>下载 Word 报告</button>
      <button hidden data-obs>处理后观测 CSV</button><button hidden data-fc>逐时预报 CSV</button>
      <p class="muted">报告采用文本与表格。图表可在可视化页面导出，AI 读图报告在读图模块下载。</p>
    </section><div class="panel"><h2>内容预览</h2><div class="obs-preview"></div></div></div></div>`;
  const style=$(root,'[name=style]'), preview=$(root,'.obs-preview'), content=$(root,'[data-contents]');
  const word=$(root,'[data-word]'), obs=$(root,'[data-obs]'), fc=$(root,'[data-fc]');
  let version=0;
  async function draw() {
    const id=++version;
    word.disabled=obs.hidden=fc.hidden=true;
    preview.textContent='正在生成预览…'; content.replaceChildren();
    try {
      const result=await request('export',{action:'preview',style:style.value,...filter()});
      if(id!==version||!root.isConnected)return;
      if(result.empty){
        preview.textContent='导入观测数据或获取数值预报后，即可生成分析报告。';
        content.innerHTML='<button data-import>导入数据</button> <button data-forecast>获取预报</button>';
        action(content,'[data-import]',()=>go('import')); action(content,'[data-forecast]',()=>go('forecast'));return;
      }
      // Server-side preview_html escapes every paragraph and table cell read from the downloaded DOCX.
      preview.innerHTML=result.preview;
      content.innerHTML=`<p>观测记录　${count(result.obsRows)} 条</p><p>预报记录　${count(result.fcRows)} 条</p>
        ${result.rainTail?'<p class="muted">预报 CSV 另含次日 00 时结束的降水尾行，不增加预报天数。</p>':''}
        ${result.notes.length?`<details><summary>数据质量与分析范围</summary>${list(result.notes)}</details>`:''}`;
      obs.hidden=!result.obsRows;fc.hidden=!result.fcRows;word.disabled=false;
      action(root,'[data-word]',()=>save('export',{action:'word',token:result.token}));
      action(root,'[data-obs]',()=>save('export',{action:'observations',...filter()}));
      action(root,'[data-fc]',()=>save('export',{action:'forecast'}));
    } catch(e) { if(id===version)preview.textContent=e.message; }
  }
  if(state.dataset)periodBar(root,draw,false);
  style.value=reportStyle;
  style.onchange=()=>{reportStyle=style.value;draw();};
  await draw();
}
