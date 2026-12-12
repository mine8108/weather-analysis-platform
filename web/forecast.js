import {api, download, esc, toast, go, state, plot, table} from './common.js';
import weatherCards from '../weather-ui/weather.js';

const by = (node, selector) => node.querySelector(selector);
const dateText = value => value ? String(value).replace('T', ' ').slice(0, 16) : '—';
const units = (number, unit = '', places = 1) => Number.isFinite(number) ? number.toFixed(places) + unit : '—';
const dark = () => document.documentElement.dataset.theme === 'dark';
const icons = {search: '⌕', refresh: '↻', add_location_alt: '＋', expand_less: '⌃',
  expand_more: '⌄', arrow_forward: '→', close: '×', check_circle: '✓', chevron_right: '›',
  humidity_percentage: '', air: '风速', eco: ''};
const star = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m12 2.8 2.9 5.9 6.5.9-4.7 4.6 1.1 6.5-5.8-3.1-5.8 3.1 1.1-6.5-4.7-4.6 6.5-.9z"/></svg>';
// Artwork is selected by location, independently from the weather and local time.
const landscapes = {
  beijing: ['北京城楼', 'sunny'], hangzhou: ['西湖与雷峰塔', 'cloudy'], nanchang: ['滕王阁', 'rain']
};
const examples = {
  sunny:['晴','12°C'], 'partly-cloudy':['晴间多云','15°C'], cloudy:['多云','16°C'],
  overcast:['阴','11°C'], fog:['雾','8°C'], rain:['小雨','14°C'], thunder:['雷雨','22°C'],
  snow:['中雪','-2°C'], night:['晴夜','7°C'], 'night-rain':['夜雨','9°C'], 'night-snow':['夜雪','-4°C']
};
function symbol(scene) {
  const cloud='<path d="M6 17a4.7 4.7 0 0 1-.3-9.4 6.5 6.5 0 0 1 12.6 1.5A4 4 0 1 1 19 17Z"/>';
  const shapes={
    sunny:'<circle cx="12" cy="12" r="6"/><path d="M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1.5 1.5m13 13L20 20M4 20l1.5-1.5m13-13L20 4"/>',
    night:'<path d="M21 14A9 9 0 0 1 10 3 9 9 0 1 0 21 14Z"/>',
    'partly-cloudy':'<path d="M6 13a5 5 0 1 1 7-6M8 1v1M1 8h1m1-5 1 1M13 3l-1 1M9 20a4 4 0 0 1 0-8 5.4 5.4 0 0 1 10 1 3.5 3.5 0 1 1 0 7Z"/>',
    rain:cloud+'<path class="wx-drops" d="m7 20-1 2m6-2-1 2m6-2-1 2"/>',
    thunder:cloud+'<path d="m14 15-4 5h4l-2 3"/>',
    snow:cloud+'<path stroke-dasharray=".5 4" stroke-width="2" d="M6 21h14"/>',
    fog:cloud+'<path d="M4 20h16M6 23h12"/>'
  };
  return `<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="1.15">${shapes[scene]||cloud}</svg>`;
}

let wall, pending;
const live = w => w && w === wall && w.root.isConnected && state.user?.id === w.owner;
const note = e => toast(e.message, 'error');

// Recheck on return or navigation. Polling an idle tab would spend upstream
// quota and keep the user's login alive without any interaction.
function refreshIfDue() {
  const w=wall;
  if (!live(w) || state.offline || document.hidden || !w.info?.visible || !w.info.cities.length ||
      w.managing || w.busy || by(w.root,'dialog[open]') || Date.now()-w.checkedAt<600000) return;
  updateWall(w).catch(note);
}
document.addEventListener('visibilitychange',refreshIfDue);
window.addEventListener('hashchange',refreshIfDue);

export async function renderWeather(root) {
  wall?.dispose?.();
  const w = wall = {root, owner: state.user?.id, expanded: false, revision: 0};
  root.classList.add('weather-view');
  try {
    const initial = await api('/api/weather');
    if (!live(w)) return;
    w.info = initial;
    paintWall(w);
    if (initial.visible && initial.cities.length && !state.offline) await updateWall(w).catch(note);
  } catch (err) {
    if (live(w)) root.textContent = err.message;
  }
}

async function updateWall(w, force = false) {
  w.checkedAt=Date.now();
  const rev = ++w.revision;
  const data = await api('/api/weather', {update: true, force});
  if (!live(w) || rev !== w.revision) return;
  w.info = data;
  if (w.managing) return;
  const dialog=by(w.root, 'dialog[open]');
  if (!dialog) paintWall(w);
  else dialog.addEventListener('close',()=>{
    if(live(w) && w.revision===rev && dialog.isConnected) paintWall(w);
  },{once:true});
}

async function saveWall(w, changes) {
  if (!live(w) || w.busy) return;
  w.busy = true;
  const rev = ++w.revision;
  try {
    const data = await api('/api/weather/preferences', changes);
    if (!live(w) || w.revision !== rev) return;
    w.info = data;
    paintWall(w);
    if (data.visible && data.cities.length && !state.offline) {
      updateWall(w).catch(note);
    }
  } finally {
    w.busy = false;
  }
}

export async function setWeatherVisible(visible) {
  const w = wall;
  if (!live(w) || !w.info) return;
  w.managing = false;
  await saveWall(w, {visible: visible ?? !w.info.visible});
  return w.info.visible;
}

export function toggleWall() {
  if (!live(wall) || !wall.info?.visible) return;
  wall.expanded=!wall.expanded;
  paintWall(wall);
}
export async function manageCities() {
  if (!live(wall) || !wall.info) return;
  if(!wall.info.visible) await setWeatherVisible(true);
  wall.managing=true;
  paintWall(wall);
  by(wall.root,'.wx-manage input')?.focus();
}
function paintWall(w) {
  if (!live(w)) return;
  const offset=by(w.root,'.wc-strip')?.scrollLeft;
  w.dispose?.();
  const {root, info} = w;
  document.dispatchEvent(new CustomEvent('weather-visibility', {detail: info.visible}));
  const expand=document.querySelector('#wall-expand');
  expand?.setAttribute('aria-expanded', String(info.visible && w.expanded));
  if (expand) {
    expand.title=w.expanded && info.visible?'收起天气墙':'展开天气墙';
    expand.setAttribute('aria-label',expand.title);
  }
  root.replaceChildren();
  if (!info.visible) return;
  root.innerHTML = '<section class="wc-root" aria-label="城市天气"></section><div class="wx-manage"></div>';
  const suggestions = !!info.suggestions;
  root.classList.toggle('wx-suggested', suggestions);
  const cards = info.cards.map(card => {
    const id=card.landmark?.id;
    const art=Object.hasOwn(landscapes,id) ? landscapes[id] : null;
    const city={...card,painting:art?id:null,temperature:card.loaded ? card.temperature+'C' : '—'};
    if (art) city.landmark={...card.landmark,name:art[0]};
    const example=state.offline && !card.loaded && (w.example || art?.[1]);
    if (example) {
      [city.condition,city.temperature]=examples[example];
      city.scene=example.replace(/^night-/,'');
      city.is_day=!example.startsWith('night');
      city.sample=true;
    }
    return city;
  });
  const data = {cards, expanded: w.expanded, theme: dark() ? 'dark' : 'light',
    session_id: 'web', entry_id: location.hash || 'import', asset_base: 'static/weather',
    today: info.today, suggested: suggestions, webpLayers:true, illustrated:true, offline:state.offline};
  w.dispose = weatherCards({parentElement: root, data, icons, setTriggerValue: (_, event) => {
    if (!live(w)) return;
    if (event.type === 'confirm') {
      pending = {city_id: event.city_id, days: event.days, source: location.hash.replace(/^#\/?/, '') || 'import',
        owner: w.owner, city: cards.find(c => c.id === event.city_id)};
      w.expanded = false;
      paintWall(w);
      if (pending.source === 'forecast' && forecastRoot?.isConnected) {
        renderForecast(forecastRoot).catch(note);
      } else go('forecast');
    } else if (event.type === 'refresh') {
      updateWall(w, true).catch(note);
    } else if (event.type === 'toggle') {
      w.expanded = !w.expanded;
      paintWall(w);
    } else if (event.type === 'manage') {
      w.managing = !w.managing;
      paintWall(w);
    }
  }});
  for (const [i,card] of [...root.querySelectorAll('.wc-card')].entries()) {
    if(cards[i].sample){
      card.title=cards[i].name+' · 离线示例，仅供预览';
      card.setAttribute('aria-label','示例天气，'+card.getAttribute('aria-label'));
      by(card,'.wc-city-line').insertAdjacentHTML('beforeend','<span class="wx-example">示例</span>');
      by(card,'.wc-high-low').hidden=true;
      by(card,'.wc-detail').hidden=true;
    }
    if(cards[i].loaded || cards[i].sample) by(card,'.wc-condition').insertAdjacentHTML('afterbegin',symbol(cards[i].scene));
    else {
      card.classList.add('wx-unavailable');
      by(card,'.wc-high-low').hidden=true;
      by(card,'.wc-detail').hidden=true;
    }
  }
  if (state.offline && w.expanded) {
    const label=document.createElement('label');
    label.className='wx-preview';
    label.textContent='离线示例';
    const select=document.createElement('select');
    select.add(new Option('各城市默认天气',''));
    for(const [key,[name]] of Object.entries(examples)) select.add(new Option(name,key));
    select.value=w.example || '';
    select.onchange=()=>{w.example=select.value;paintWall(w);by(root,'.wx-preview select')?.focus({preventScroll:true});};
    label.append(select);
    by(root,'.wc-toolbar').append(label);
  }
  if (!w.expanded) {
    const toolbar = by(root, '.wc-toolbar');
    toolbar.append(by(root, '.wc-strip-actions'));
    if (cards.length <= 3) toolbar.classList.add('wx-few');
    [...root.querySelectorAll('.wc-card')].forEach((card, i) => {
      const slot = document.createElement('div');
      slot.className = 'wx-slot';
      card.replaceWith(slot);
      slot.append(card);
      const city = (info.suggestions || info.cities)[i];
      const text = (suggestions ? '关注' : '取消关注') + city.zh;
      if (!cards[i].loaded && !cards[i].sample) {
        by(card, '.wc-temperature').textContent = suggestions ? '查看预报 →' : '暂无数据';
        by(card, '.wc-condition').textContent = suggestions ? '关注后查看天气' : '城市天气';
        card.title = city.zh + ' · ' + cards[i].coordinates + ' · 暂无天气数据';
      }
      slot.insertAdjacentHTML('beforeend', `<div class="wx-tools">
        <button type="button" title="${esc(text)}" aria-label="${esc(text)}" aria-pressed="${!suggestions}">${star}</button></div>`);
      const follow = by(slot,'.wx-tools button');
      follow.onclick = () => saveWall(w, {cities: suggestions ? [city] : info.cities.filter((_, j) => j !== i)}).catch(note);
    });
    if (offset) by(root,'.wc-strip').scrollLeft=offset;
  }
  if (info.message) {
    const hint = document.createElement('p');
    hint.className = 'muted';
    hint.textContent = info.message;
    root.append(hint);
  }
  if (w.managing) management(w);
}

function management(w) {
  const area = by(w.root, '.wx-manage');
  const {cities, maximum} = w.info;
  area.innerHTML = `<section class="panel stack">
    <div class="row"><strong>管理关注城市 · ${cities.length} / ${maximum}</strong>
      <button type="button" data-done>完成</button></div>
    <form class="row"><label>城市名称或坐标<input required name="q" maxlength="100" placeholder="南昌、北京或 28.68, 115.86"></label>
      <button class="primary">搜索</button><button type="button" data-geo>定位</button></form>
    <div class="row" role="status" data-results></div>
    <div class="row">${cities.map((c, i) => `<button type="button" data-remove="${i}" title="移除关注">
      ${esc(c.zh)} · ${c.lat.toFixed(2)}°, ${c.lon.toFixed(2)}°　×</button>`).join('')}</div></section>`;
  const results = by(area, '[data-results]');
  const form = by(area, 'form');
  let sequence = 0;
  const lookup = async query => {
    const id = ++sequence;
    results.textContent = '正在查找地点…';
    try {
      const data = await api('/api/weather/search', {query});
      if (!area.isConnected || id !== sequence) return;
      results.replaceChildren();
      if (!data.cities.length) results.textContent = '未找到城市，请尝试经纬度。';
      for (const city of data.cities) {
        const btn = document.createElement('button');
        btn.textContent = `＋ ${[city.zh, city.region, city.en].filter(Boolean).join(' · ')}　${city.lat.toFixed(2)}°, ${city.lon.toFixed(2)}°`;
        btn.onclick = () => saveWall(w, {cities: [...cities, city]}).catch(note);
        results.append(btn);
      }
    } catch (err) { if (id === sequence) results.textContent = err.message; }
  };
  by(area, '[data-done]').onclick = () => { w.managing = false; paintWall(w); };
  form.onsubmit = e => { e.preventDefault(); lookup(form.elements.q.value); };
  by(area, '[data-geo]').onclick = () => {
    if (!navigator.geolocation) { results.textContent = '当前浏览器不支持定位，请手动输入地点。'; return; }
    results.textContent = '正在定位…';
    navigator.geolocation.getCurrentPosition(pos => {
      if (area.isConnected) lookup(`${pos.coords.latitude.toFixed(5)},${pos.coords.longitude.toFixed(5)}`);
    }, () => { results.textContent = '定位未成功，请手动输入地点。'; },
    {enableHighAccuracy: false, timeout: 10000, maximumAge: 600000});
  };
  area.querySelectorAll('[data-remove]').forEach(btn => {
    btn.onclick = () => saveWall(w, {cities: cities.filter((_, i) => i !== Number(btn.dataset.remove))}).catch(note);
  });
  form.elements.q.focus({preventScroll: true});
}

let forecastRoot, queryDraft;
document.addEventListener('module-reset', event => {
  if (event.detail === 'forecast') {
    pending = queryDraft = null;
    if (live(wall) && wall.info?.visible) {
      wall.info.cards.forEach(card => { card.active = false; });
      paintWall(wall);
    }
  }
});
const metric = (name, value, detail = '') => `<article><small>${esc(name)}</small><strong>${esc(value)}</strong>
  <span>${esc(detail)}</span></article>`;

function parameters(ctx) {
  return `<form class="fc-query">
    <label>纬度<input name="lat" type="number" min="-90" max="90" step="any" value="${ctx?.city.lat ?? 39.94}" required></label>
    <label>经度<input name="lon" type="number" min="-180" max="180" step="any" value="${ctx?.city.lon ?? 116.85}" required></label>
    <label>预报天数<input name="days" type="number" min="1" max="16" step="1" value="${ctx?.days ?? 7}" required></label>
    <label>数值模式<select name="model"><option value="gfs_seamless">GFS 无缝混合</option>
      <option value="blend" ${ctx?.model === null ? 'selected' : ''}>自动混合</option></select></label>
    <button class="primary">获取预报</button></form>`;
}

function advice(data) {
  const {analysis: a, life} = data;
  const p = a.precision, trend = p.temp_trend;
  const risks = [...a.warnings, ...a.coupling];
  const recommendations = (title, list) => list.length ? `<aside><h3>${title}</h3><ul>
    ${list.map(item => `<li>${esc(item)}</li>`).join('')}</ul></aside>` : '';
  const extra = (label, value, note) => `<div><dt>${esc(label)}</dt><dd>${esc(value)}</dd>
    ${note ? `<dd class="fc-detail">${esc(note)}</dd>` : ''}</div>`;
  const phrases = text => esc(text).replace(/[，、+]/g, '$&<wbr>');
  return `<section class="panel fc-advice">
    <header class="fc-brief">
      <h2>预报分析与建议</h2>
      <p>${esc(a.summary)}</p>
      <div class="fc-risks">${risks.map(item => `<article><strong>${esc(item.type)} · ${esc(item.level || item.severity)} ${esc(item.level_num || '')}</strong>
        <p>${esc(item.detail)}</p></article>`).join('')}</div>
      <small>${risks.length ? '' : '有效时次未触发本工具的风险阈值。'}阈值提示用于学习分析，实际行动请以当地气象部门发布的预警为准。</small>
    </header>
    <section class="fc-guide">
      <h3>生活出行指南</h3>
      ${life.length ? `<dl class="fc-life">${life.map(v => `<div>
        <dt data-index-name="${esc(v.name)}">${esc(v.name)}</dt>
        <dd><strong>${esc(v.level)}</strong> <span class="fc-score">· ${esc(typeof v.score === 'number' ? +v.score.toFixed(1) : v.score)}</span></dd>
        <dd class="fc-detail">${phrases(v.advice)}</dd>
      </div>`).join('')}</dl>` : '<p class="muted">当前资料不足。</p>'}
      <div class="grid">${recommendations('出行建议', a.recommendations.travel)}${recommendations('农业建议', a.recommendations.agri)}</div>
    </section>
    <section class="fc-range">
      <h3>变化特征与数据范围</h3>
      <div class="fc-metrics">
        ${metric('日最高气温变化', units(trend.diff_mean, ' °C'), Number.isFinite(trend.diff_mean)
          ? `末段与首段各 ${trend.block_days} 日均值之差` : '有效日数不足')}
        ${metric('日际波动', trend.volatility, '标准差 ' + units(trend.overall_std, ' °C'))}
        ${metric('最长连续高温', p.consecutive_hot + ' 天', p.hot_streak.length ? p.hot_streak.at(0) + ' 起' : '')}
        ${metric('最大日较差', units(p.diurnal.max_range[0], ' °C'), p.diurnal.max_range[1])}
      </div>
      ${Number.isFinite(trend.diff_std) ? `<p class="fc-method">首尾两段日最高气温标准差的平方和开方为 ${units(trend.diff_std,' °C')}。</p>` : ''}
      <dl class="fc-extra">
        ${extra('平均日较差', units(p.diurnal.mean_range, ' °C'))}
        ${extra('最低气温达到 25°C', `共 ${p.diurnal.warm_nights} 天`)}
        ${extra('最长连续降水', p.consecutive_rain + ' 天', p.precip_summary)}
        ${p.max_6h_precip ? extra('最大 6 小时分段降水', units(p.max_6h_precip[0], ' mm'), `从 ${dateText(p.max_6h_precip[1])} 起`) : ''}
      </dl>
    </section>
  </section>`;
}

function verificationForm(data) {
  const serverDay = Date.parse(data.today + 'T00:00:00Z');
  const valid = Number.isFinite(serverDay) && new Date(serverDay).toISOString().slice(0,10) === data.today;
  const beijingDay = valid ? serverDay : Date.now() + 8 * 3600000;
  const shifted = offset => new Date(beijingDay - offset * 86400000).toISOString().slice(0,10);
  const online = !!data.context && !state.offline;
  return `<details class="panel fc-verify" ${online ? '' : 'open'}><summary>预报验证</summary>
    <p class="muted" data-method></p>
    <form class="row">
      <label>预报来源<select name="mode">${online ? '<option value="online">当前地点和模式</option>' : ''}
        <option value="local">本地逐时预报</option></select></label>
      <label>观测来源<select name="source">${state.dataset ? '<option value="session">已导入观测</option>' : ''}
        ${online ? '<option value="archive">Open-Meteo 历史资料</option>' : ''}
        <option value="upload">上传观测文件</option></select></label>
      <label>起始日<input name="start" type="date" data-default="${shifted(3)}"></label>
      <label>结束日<input name="end" type="date" data-default="${shifted(1)}"></label>
      <label>预报文件<input type="file" name="forecast" accept=".csv,.txt,.xlsx"></label>
      <label>观测文件<input type="file" name="file" accept=".csv,.txt,.xlsx"></label>
      <label>预报站号<input name="fc_station" placeholder="多站点时填写"></label>
      <label>观测站号<input name="station" placeholder="多站点时填写"></label>
      <button class="primary">运行预报验证</button></form>
    <small class="muted">支持 CSV、TXT、XLSX。单个文件最多 20 MiB，总请求不超过 25 MiB。按北京时间整点配对，每小时取首次记录。请提供时间列和至少一个共同气象要素。</small>
    <div class="fc-validation stack" aria-live="polite"></div></details>`;
}

function bindVerification(root, request_id) {
  const form = by(root, '.fc-verify form');
  const output = by(root, '.fc-validation');
  const {source, file, station, forecast, fc_station, mode, start, end} = form.elements;
  const sourceChoice = () => {
    file.disabled = file.parentElement.hidden = source.value !== 'upload';
    file.required = !file.disabled;
    station.disabled = station.parentElement.hidden = source.value === 'archive';
  };
  mode.onchange = () => {
    const local = mode.value === 'local';
    const archive = by(source, '[value=archive]');
    if (archive) {
      archive.hidden = archive.disabled = local;
      if (local && source.value === 'archive') source.value = 'upload';
    }
    fc_station.disabled = fc_station.parentElement.hidden = !local;
    forecast.disabled = forecast.parentElement.hidden = !local;
    forecast.required = local;
    for (const field of [start, end]) {
      field.required = !local;
      field.value = local ? '' : field.dataset.default;
    }
    by(root, '[data-method]').textContent = local
      ? '使用本地预报和观测数据，无需联网。日期留空时采用预报文件的日期范围，最多 366 天。'
      : '按当前地点与模式取历史窗口资料，反映同窗口的模式估计，不能代表提前多日的预报技巧。';
    sourceChoice();
  };
  source.onchange = sourceChoice;
  mode.onchange();
  form.onsubmit = async event => {
    event.preventDefault();
    const payload = new FormData(form);
    if (request_id) payload.set('request_id', request_id);
    output.textContent = '正在配对并计算误差…';
    by(form, 'button').disabled = true;
    try {
      const data = await api('/api/forecast/verify', payload);
      if (!output.isConnected) return;
      const rows = Object.entries(data.variables).map(([key, name]) => {
        const m = data.metrics[key];
        return {'变量': name, MAE: units(m.mae, '', 3), RMSE: units(m.rmse, '', 3),
          '偏差（预报 − 对照）': units(m.bias, '', 3), '相关系数 r': units(m.r, '', 3), '样本数': m.n};
      });
      output.innerHTML = `<h3>配对时次 ${data.count} 个</h3>${table(rows)}
        <label>查看变量<select>${Object.entries(data.variables).map(([key,name]) =>
          `<option value="${esc(key)}">${esc(name)}</option>`).join('')}</select></label>
        <div class="fc-pairs grid"><div></div><div></div></div><div class="fc-overlay"></div>`;
      const draw = figures => Promise.all([by(output, '.fc-pairs > div:first-child'), by(output, '.fc-overlay'),
        by(output, '.fc-pairs > div:last-child')].map((el,i) => plot(el, figures[i])));
      const select = by(output, 'select');
      select.onchange = async () => {
        select.disabled = true;
        try {
          const figures = await api('/api/forecast/variable', {token: data.token, variable: select.value});
          if (select.isConnected) await draw(figures);
        } catch (err) { note(err); } finally { select.disabled = false; }
      };
      await draw(data.figures);
    } catch (err) { output.textContent = err.message; } finally { by(form, 'button').disabled = false; }
  };
}

function forecasts(data) {
  const {context: c, summary: s, current, trend, horizon: h, peaks, wind_stats: ws} = data;
  const provider = c.provider_metadata;
  return `<section class="panel stack">
    <div class="fc-metrics">
      ${metric('最高气温', units(s.maximum.value, ' °C'), dateText(s.maximum.time))}
      ${metric('最低气温', units(s.minimum.value, ' °C'), dateText(s.minimum.time))}
      ${metric(s.precipitation_complete ? '累计降水' : '有效时次降水小计', units(s.precipitation, ' mm'), `${s.valid_rain_hours} / ${s.hours} 有效间隔`)}
      ${metric('最大风速', units(s.wind_maximum.value, ' m/s'), dateText(s.wind_maximum.time))}
    </div>
    <div class="row fc-heading"><h2>气温与降水趋势</h2><button data-csv>下载逐时预报 CSV</button></div>
    <form class="row fc-options">
      <label>降水累计窗口<select name="hours">${[1,3,6,12,24].map(n =>
        `<option value="${n}" ${n === 12 ? 'selected' : ''}>${n} 小时</option>`).join('')}</select></label>
      <label><input name="apparent" type="checkbox" checked> 体感温度</label>
      <label><input name="probability" type="checkbox" ${trend.has_probability ? '' : 'disabled'}>
         降水概率${trend.has_probability ? '' : '（暂无）'}</label></form>
    <div data-trend></div><small class="muted" data-window></small>
    <details><summary>来源与时间口径</summary>
      <p>${esc(c.source)} · 北京时间 UTC+8 · 接收时间 ${dateText(c.received_at)} UTC</p>
      <p>${provider.fetched_at ? `接口获取于 ${dateText(provider.fetched_at)} UTC。` : '本次命中服务端缓存。'}
        接口未提供模式起报时次，图中时间为预报有效时间。逐时降水代表对应时次前一小时的累计。</p>
    </details>
    ${current ? `<details><summary>${current.fallback ? '最近预报时次' : '当前模式天气'} · ${esc(dateText(current.valid_at))}</summary>
      <div class="fc-metrics">${metric('气温',units(current.temperature,' °C'))}${metric('体感温度',units(current.apparent_temperature,' °C'))}
      ${metric('相对湿度',units(current.humidity,' %',0))}${metric('10 m 风速',units(current.wind_speed,' m/s'))}</div></details>` : ''}
    ${data.notices.map(text => `<p class="muted">${esc(text)}</p>`).join('')}
  </section>
  ${data.air ? `<section class="panel stack"><h2>空气质量预报</h2>
    <div data-air></div>
    <small class="muted">CAMS 全球大气成分预报 · Open-Meteo · ${esc(data.aq_standard)} · PM2.5 和 PM10 采用逐时浓度近似。
      ${c.days > 7 ? '仅提供前 7 天，后续时段暂无资料。' : ''}</small></section>` : ''}
  <section class="panel stack"><h2>未来 72 小时高温与体感温度</h2>
    <p class="muted">${dateText(h.first)} 至 ${dateText(h.last)}，已获得 ${h.present} / 72 个整点时次。
      ${h.complete ? '' : '资料不完整，结果仅覆盖已有时次。'}</p>
    <div data-heat></div>
    <div class="fc-metrics">${metric('最高气温',units(peaks.temperature, ' °C'))}
      ${metric('最高体感温度',units(peaks.apparent, ' °C'))}${metric('Rothfusz 热指数峰值',units(peaks.heat_index,' °C'))}</div>
    <p class="${peaks.temperature >= 35 ? 'fc-alert' : 'muted'}">${peaks.temperature == null ? '暂无有效气温，无法判断。' :
      peaks.temperature >= 35 ? '有效预报时次达到 35°C 高温阈值。' : '有效预报时次未达到 35°C。'} 热指数仅在气温至少 26.7°C 且相对湿度大于 40% 时计算。</p>
  </section>
  <section class="panel stack"><h2>风玫瑰预报</h2>
    ${ws ? `<p>主导风向为 ${esc(ws.dominant_cn)}（${esc(ws.dominant_en)}），占非静风时次 ${ws.dominant_pct}%，静风占全部有效时次 ${ws.calm_pct}%。</p>
      <div data-wind></div><small class="muted">方位表示来向，半径表示出现频率，颜色对应风速分档。静风低于 0.5 m/s，不计入玫瑰。</small>` :
      '<p class="muted">缺少有效风向或风速。</p>'}</section>
  ${advice(data)}`;
}

function bindPlots(root, data) {
  const request_id = data.context.request_id;
  const form = by(root, '.fc-options');
  const draw = trend => {
    by(root,'[data-window]').textContent = `柱位表示前 ${trend.hours} 小时的区间中心。缺测或边界不完整的 ${trend.incomplete} 个窗口留空。`;
    return plot(by(root, '[data-trend]'), trend.figure);
  };
  let revision = 0;
  form.onchange = async () => {
    const key = ++revision;
    try {
      const trend = await api('/api/forecast/trend', {request_id, hours: +form.elements.hours.value,
        apparent: form.elements.apparent.checked, probability: form.elements.probability.checked});
      if (form.isConnected && key === revision) await draw(trend);
    } catch (err) { note(err); }
  };
  by(root, '[data-csv]').onclick = () => download('/api/forecast/download', {request_id}, 'forecast.csv').catch(note);
  draw(data.trend).catch(note);
  for (const name of ['air','heat','wind']) {
    if (data[name]) plot(by(root, `[data-${name}]`), data[name]).catch(note);
  }
}

let viewId = 0;
export async function renderForecast(root) {
  const id = ++viewId;
  forecastRoot = root;
  root.classList.add('forecast-view', 'stack');
  const intent = pending?.owner === state.user?.id ? pending : null;
  pending = null;
  if (intent?.city) {
    queryDraft = {owner: intent.owner, fields: {lat: intent.city.lat, lon: intent.city.lon,
      days: intent.days, model: 'gfs_seamless'}};
  }
  const alive = () => id === viewId && root.isConnected;
  async function load(params, route = '/api/forecast') {
    const status = by(root, '[data-fc-status]');
    if (status) status.textContent = '正在读取预报…';
    root.setAttribute('aria-busy', 'true');
    try {
      const data = await api(route, params);
      if (alive()) {
        if (params) queryDraft = null;
        render(data);
      }
    } catch (err) {
      if (!alive()) return;
      if (!by(root, '.fc-query')) {
        if (!params || !intent) throw err;
        const saved = await api('/api/forecast');
        if (alive()) render(saved);
      }
      if (alive()) {
        const feedback = by(root, '[data-fc-status]');
        feedback.textContent = err.message + (by(root, '.fc-options') ? ' 下方保留上次成功加载的预报。' : '');
        feedback.classList.add('error');
      }
    } finally { if (alive()) root.removeAttribute('aria-busy'); }
  }
  function render(data) {
    const c = data.context;
    if (window.Plotly) root.querySelectorAll('.js-plotly-plot').forEach(el => window.Plotly.purge(el));
    root.innerHTML = `<header class="row fc-heading"><div>
      <h1>${c ? esc(c.city.name) + ' · ' : ''}数值预报</h1>
      <p class="muted">${c ? `${c.city.lat.toFixed(3)}°, ${c.city.lon.toFixed(3)}° · ${esc(c.source)} · ${dateText(c.coverage_start)} 至 ${dateText(c.coverage_end)}` : '逐时预报、空气质量与气象要素分析'} · 北京时间</p>
      </div><div class="row">
      ${c && c.source_route !== 'forecast' ? '<button data-back>返回来源模块</button>' : ''}
      ${data.previous ? '<button data-previous>上一份结果</button>' : ''}
      </div></header>
      <section class="panel">${parameters(c)}
       <div role="status" data-fc-status></div></section>
       ${c ? forecasts(data) : ''}${verificationForm(data)}`;
    bindVerification(root, c?.request_id);
    if (state.offline) by(root, '[data-fc-status]').textContent = '在线预报需要登录，当前可使用下方的本地预报验证。';
    const form = by(root, '.fc-query');
    form.oninput = () => {
      queryDraft = {owner: state.user.id, fields: Object.fromEntries(new FormData(form))};
      const status = by(root, '[data-fc-status]');
      status.classList.remove('error');
      if (c) status.textContent = '参数已调整，获取预报后更新下方结果。';
    };
    if (queryDraft && queryDraft.owner === state.user.id) {
      for (const [name, value] of Object.entries(queryDraft.fields)) form.elements[name].value = value;
      form.oninput();
    }
    form.onsubmit = e => {
      e.preventDefault();
      if (root.hasAttribute('aria-busy')) return;
      const {lat, lon, days, model} = form.elements;
      load({lat: +lat.value, lon: +lon.value, days: +days.value, model: model.value === 'blend' ? null : model.value});
    };
    if (by(root, '[data-back]')) by(root, '[data-back]').onclick = () => go(c.source_route);
    if (data.previous) by(root,'[data-previous]').onclick = () => load({request_id:c.request_id}, '/api/forecast/previous');
    if (c) {
      bindPlots(root, data);
      if (live(wall) && wall.info?.visible && !wall.managing && !by(wall.root,'dialog[open]')) {
        wall.info.cards.forEach(card => { card.active = card.id === c.city_id; });
        paintWall(wall);
      }
    }
  }
  root.innerHTML = '<div role="status" data-fc-status>正在读取预报…</div>';
  await load(intent && !state.offline ? {
    city_id: intent.city_id, days: intent.days, source: intent.source
  } : undefined);
}
