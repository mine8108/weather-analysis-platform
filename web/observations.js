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
  if (detail === 'charts') { lastMode = 'dashboard'; state.obsStation = ''; }
  if (detail === 'export') reportStyle = 'professional';
});
const glyphs = {
  cloud: 'M7 18H6a5 5 0 0 1-1-9.9A7 7 0 0 1 18.7 8A5 5 0 0 1 19 18h-2 M12 20V10m-3.5 3.5 3.5-3.5 3.5 3.5',
  pencil: 'M3 21l1-5L17 3a2 2 0 0 1 3 0l1 1a2 2 0 0 1 0 3L8 20zM15 5l4 4',
  globe: 'M22 12a10 10 0 1 0-20 0 10 10 0 1 0 20 0M2 12h20M12 2c6 2 6 18 0 20-6-2-6-18 0-20',
  layers: 'M2 6a10 4 0 1 0 20 0 10 4 0 1 0-20 0M2 6v12a10 4 0 0 0 20 0V6M2 12a10 4 0 0 0 20 0',
  clock: 'M22 12a10 10 0 1 0-20 0 10 10 0 1 0 20 0M12 6v6l4 2',
  file: 'M5 2h10l5 5v15H5zM14 2v6h6',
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
  target.hidden = false;
  target.innerHTML = `<div class="obs-heading"><div><h2>数据检查</h2><p class="muted">${esc(report.source)}　${esc(report.method || '')}</p></div>
    <div class="row"><button data-new>继续导入</button><button class="primary" data-next>前往可视化分析</button></div></div>
    <div class="obs-metrics">${metric('观测记录',count(report.rows))}${metric('质量评分',report.score+'/100')}${metric('缺失率',report.missing+'%')}${metric('待核查项目',report.issues.length)}</div>
    ${report.issues.length?`<details open><summary>质控结果</summary>${list(report.issues.map(i=>`${i.field} · ${i.type}　${i.detail}`))}</details>`:''}
    <details><summary>字段识别　${report.known.length} / ${report.columns.length}</summary>
      <p>已识别　${esc(report.known.join('、') || '无')}</p><p>其他字段　${esc(unknown.join('、') || '无')}</p></details>
    <details open><summary>数据预览 · 前 ${report.preview.length} 条</summary>${table(report.preview)}</details>
    <div data-period></div><small class="muted" data-selected></small>
    <div class="row"><button data-ai>AI 读图解析</button>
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
    await accept(data);
    reset();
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
    <div data-draft></div><div class="row"><label class="obs-check"><input type="checkbox" name="append" checked>追加到当前数据集，重复时间与站点保留最新记录</label>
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
    try {
      await accept({kind:'manual',rows,append:$(pane,'[name=append]').checked});
      draftRows=rows=[];
    } catch(e) { toast(e.message,'error'); }
    finally { render(); }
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
  const labels = keys=>Object.fromEntries(keys.map(k=>[k,k]));
  const chooseMany = (key,label,items,defaults)=>`<label>${label}<select name="${key}" multiple size="5" required>${items.map(n=>`<option value="${n}" ${defaults.includes(n)?'selected':''}>${n}</option>`).join('')}</select></label>`;
  pane.innerHTML=`<form class="stack">
    <div class="grid"><label>常用组合<select name="preset"><option value="">手动选择</option>${options(labels(Object.keys(catalog.presets)))}</select></label>
    <label>数据产品<select name="product">${options(labels(Object.keys(catalog.products)))}</select></label></div>
    <div data-product></div>
    <div class="grid">${chooseMany('years','年份',catalog.years,[catalog.years.at(-1)])}
      ${chooseMany('months','月份',Array.from({length:12},(_,i)=>i+1),[1])}
      ${chooseMany('levels','气压层 (hPa)',catalog.levels,['500','850'])}</div>
    <small class="muted">按住 Ctrl 或 Command 可多选年份、月份和气压层。</small>
    <div data-vars class="grid"></div><div data-exclusions></div>
    <div class="obs-metrics">${['北界','西界','南界','东界'].map((v,i)=>`<label>${v}<input type="number" name="area" value="${[41,115,39,118][i]}" step="any" min="-${i%2?180:90}" max="${i%2?180:90}" required></label>`).join('')}</div>
    <div class="row"><button type="submit">核对请求参数</button><button type="button" class="primary" data-zip disabled>下载 ERA5 脚本包</button></div>
    <div data-estimate></div>
    <details><summary>如何在本地获取 ERA5 数据</summary><ol>
      <li>登录 Copernicus CDS，在产品下载页接受数据许可。</li>
      <li>在个人资料页生成 API Key，仅在本机按压缩包中的 .cdsapirc.example 配置凭证。将服务地址设为 https://cds.climate.copernicus.eu/api。</li>
      <li>解压后在该目录打开终端，先执行 <code>python -m pip install -r requirements.txt</code>，再执行 <code>python era5_download.py</code>。</li>
      <li>请求可能排队。若 CDS 提示成本超限，可分批下载。小时数据默认为 24 个整点，月份按完整月估计。</li>
      <li>下载完成后回到文件上传页，导入脚本导出的 CSV。</li></ol></details></form>`;
  const form=$(pane,'form'), {preset,product,levels}=form.elements;
  const estimate=$(pane,'[data-estimate]'), zip=$(pane,'[data-zip]');
  let checked;
  function invalidate(){checked=null;zip.disabled=true;estimate.replaceChildren();}
  form.oninput=invalidate;
  function selectProduct(picks=null) {
    invalidate();
    const meta=catalog.products[product.value];
    levels.disabled=levels.parentElement.hidden=meta.type!=='pressure';
    $(pane,'[data-product]').innerHTML=`<p>${esc(meta.resolution)}　${esc(meta.coverage)}　${esc(meta.product_type?.join(', ') || meta.dataset)}　上限 ${count(meta.field_limit)} 个字段</p>
      <p class="muted">${esc(meta.notes)}　<a target="_blank" rel="noreferrer" href="${esc(meta.url)}">打开 CDS 产品页 ↗</a></p>`;
    $(pane,'[data-vars]').innerHTML=catalog.groups.map(group=>{
      const members=Object.entries(meta.variables).filter(([,v])=>v.group===group);
      if (!members.length)return '';
      return `<fieldset><legend>${esc(group)}</legend>${members.map(([id,v],i)=>
        `<div title="${esc(v.note)}">${check('variables',id,`${v.label} · ${v.unit}`,picks?picks.includes(id):!i)}
        <small class="muted">${esc(id)} ${esc(catalog.scales[v.scale]||'')}</small></div>`).join('')}</fieldset>`;
    }).join('');
    const unsupported=Object.values(meta.unsupported||{});
    $(pane,'[data-exclusions]').innerHTML=unsupported.length?
      `<details><summary>本产品未提供的变量</summary>${unsupported.map(item=>`<p>${esc(item.label)} · ${esc(item.reason)} ${catalog.products[item.switch_to]?`<button type="button" data-switch="${esc(item.switch_to)}">切换产品</button>`:''}</p>`).join('')}</details>`:'';
    all(pane,'[data-switch]').forEach(btn=>btn.onclick=()=>{product.value=btn.dataset.switch;product.onchange();});
  }
  product.onchange=()=>{preset.value='';selectProduct();};
  preset.onchange=()=>{
    const picked=catalog.presets[preset.value];
    if(picked)product.value=picked.product;
    selectProduct(picked?.variables);
  };
  selectProduct();
  submit(form,async fd=>{
    const draft = Object.fromEntries(['years','months','levels','variables','area'].map(k=>[k,fd.getAll(k)]));
    draft.product=product.value;
    const previous=new URLSearchParams(fd).toString();
    const result=await request('era5',draft);
    if(previous!==new URLSearchParams(new FormData(form)).toString())return;
    checked=draft;
    zip.disabled=result.count>result.limit;
    estimate.innerHTML=`<p>预计 ${count(result.count)} / ${count(result.limit)} 个字段。${zip.disabled?'请减少变量、年份或层次。':''}</p>
      <details open><summary>CDS 参数清单</summary><pre>${esc(result.preview)}</pre></details>`;
  });
  action(pane,'[data-zip]',()=>save('era5',{...checked,zip:true}));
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
    ${allowCsv?`<button data-csv>${icon('down')}导出当前范围</button>`:''}</div>`;
  const summary=box.closest('.obs-range')?.querySelector('summary');
  if(summary) summary.textContent=rangeTitle();
  const changed=async()=>{
    if(summary) summary.textContent=rangeTitle();
    await onChange();
  };
  function rangeTitle(){
    const dates=state.dateRange || (ds.start&&ds.end ? [ds.start,ds.end] : []);
    return ['筛选范围',dates.join(' 至 '),state.obsStation||''].filter(Boolean).join(' · ');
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
  return `<section class="panel"><div class="obs-heading"><h2>观测事件</h2><span>质量评分 ${esc(data.score)} / 100</span></div>
    ${data.warnings.length?data.warnings.map(w=>`<div class="obs-warning"><strong>${esc(w.type)} · ${esc(w.level)}</strong>　${esc(w.detail)}</div>`).join(''):
      `<p class="muted">${data.status==='complete'?'当前范围未检出预警事件。':'当前可判定的项目中未检出预警事件。'}</p>`}
    ${data.notes.length?`<details><summary>数据质量与检测范围</summary>${list(data.notes)}</details>`:''}
    ${data.public.length?`<details><summary>公众出行建议</summary>${list(data.public)}</details>`:''}
    ${data.agriculture.length?`<details><summary>农业生产建议</summary>${list(data.agriculture)}</details>`:''}</section>`;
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
    if(output.dualStations) html+=field('station','站点',Object.fromEntries(output.dualStations.map(s=>[s,s])),params.station);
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
        <p class="muted">当前 ${count(output.rows)} / ${count(state.dataset.rows)} 条记录 · 图表与报告共用筛选范围，部分图表等间隔抽稀。统计和 CSV 保留完整数据。</p>
        ${output.tables.map(t=>`<section class="panel"><h2>${esc(t.title)}</h2>${table(t.data,500)}</section>`).join('')}
        ${!output.figures.length&&!output.tables.length?'<p class="empty">当前范围缺少此图所需的有效要素。</p>':''}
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
