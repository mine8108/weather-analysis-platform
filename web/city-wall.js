import {api, esc, go, state, toast} from './common.js';
import {rainLayers, rainSwitch} from './weather-effects.js';

const glyphs = {
  pin: 'M20 10c0 5.5-8 12-8 12S4 15.5 4 10a8 8 0 1 1 16 0ZM15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  drop: 'M12 2C10 6 4 10.8 4 15a8 8 0 0 0 16 0c0-4.2-6-9-8-13Z',
  wind: 'M3 8h11a3 3 0 1 0-3-3M1 12h18a3 3 0 1 0-2.7-4.3M4 16h10a3 3 0 1 1-3 3',
  settings: 'M2 7h4m6 0h10m-20 10h10m6 0h4M6 7a3 3 0 1 0 6 0 3 3 0 0 0-6 0Zm6 10a3 3 0 1 0 6 0 3 3 0 0 0-6 0Z',
  search: 'M3 10a7 7 0 1 0 14 0 7 7 0 1 0-14 0Zm12 5 6 6',
  star: 'm12 2 3.03 6.37 6.97 1.02-5.05 4.93 1.2 6.98L12 18l-6.15 3.3 1.2-6.98L2 9.39l6.97-1.02Z',
  plus: 'M12 4v16M4 12h16',
  grid: 'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  list: 'M4 5h1m4 0h11M4 12h1m4 0h11M4 19h1m4 0h11',
  locate: 'M12 2v4m0 12v4M2 12h4m12 0h4M4.5 12a7.5 7.5 0 1 1 15 0 7.5 7.5 0 1 1-15 0ZM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 1 0 0-5Z',
  eye: 'M2 12Q12-3 22 12Q12 27 2 12ZM12 8.5a3.5 3.5 0 1 1 0 7 3.5 3.5 0 1 1 0-7Z',
  hide: 'M3 3l18 18M10 5q7-1 12 7l-3 4M6 7 2 12q6 9 14 6M9 10a3.5 3.5 0 0 0 5 5',
  close: 'M5 5l14 14M5 19 19 5',
  up: 'M12 21V3M5 10l7-7 7 7',
  lower: 'M12 3v18M5 14l7 7 7-7',
  trash: 'M3 6h18M9 6V3h6v3M5 6l1.3 14a1 1 0 0 0 1 1h9.4a1 1 0 0 0 1-1L19 6m-9 4v7m4-7v7',
  swap: 'M3 7h17l-4-4M21 17H4l4 4',
  refresh: 'M20 11a8 8 0 1 0-2 7M20 4v7h-7',
  back: 'M20 12H4l6-6M4 12l6 6'
};
const icon = (name, size = 19) => `<svg class="cw-icon" width="${size}" height="${size}" aria-hidden="true" viewBox="0 0 24 24"><path d="${glyphs[name]}"/></svg>`;
const by = (root, selector) => root.querySelector(selector);
const coords = c => `${c.lat.toFixed(4)}°, ${c.lon.toFixed(4)}°`;
const same = (a, b) => ['lat', 'lon'].every(k => a[k].toFixed(5) === b[k].toFixed(5));
const area = c => c.province || (c.region === '自定义' ? '' : c.region);
const plain = ({zh, lat, lon, region, en, capital}) => ({zh, lat, lon, region, en, capital});
const stamp = time => String(time || '').replace('T',' ').slice(0, 16);
const value = (v, suffix = '', digits = 0) => Number.isFinite(v) ? Number(v.toFixed(digits)) + suffix : '—';
const temp = text => value(parseFloat(text),'°');
const dateInBeijing = () => new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', month:'long',
  day:'numeric', weekday:'short', hour:'2-digit', minute:'2-digit', hour12:false}).format(new Date()).replace(/日(周|星期)/,'日 $1').replace(/([一二三四五六日])\s+(\d\d:\d\d)/,'$1 · $2');
const iconBtn = (action, glyph, label, i = '', disabled = false) =>
  `<button class="cw-plain" data-act="${action}" data-i="${i}" aria-label="${esc(label)}" title="${esc(label)}" ${disabled?'disabled':''}>${icon(glyph)}</button>`;

// Render a single complete scene. The server supplies only versioned local assets.
function panorama(art, backup = false) {
  const image = backup ? art?.fallback : art?.image;
  if (!image) return '';
  const [top, middle, low] = image.tones, [width, height] = image.size;
  // Decide per image, including the fallback. A painted night must not be graded twice.
  const night = art.night && image.key !== 'sky-night';
  const treatment = !night ? '' : image.key.endsWith('-night') ? 'cw-lit' : 'cw-night';
  const source = image.avif ? `<source type="image/avif" srcset="${esc(image.avif)}">` : '';
  return `<span class="cw-art ${treatment} ${art.overcast?'cw-overcast':''} ${art.downpour?'cw-downpour':''}" aria-hidden="true"
    data-key="${esc(image.key)}" style="--cw-top:${esc(top)};--cw-mid:${esc(middle)};--cw-low:${esc(low)}">
    <picture>${source}<img alt="" src="${esc(image.src)}" width="${width}" height="${height}" decoding="async" draggable="false"></picture>
    ${art.downpour ? rainLayers() : ''}</span>`;
}
function imageFallback(node, art) {
  const img = by(node, '.cw-art img');
  if (!img) return;
  const fail = () => {
    if (!node.contains(img)) return;
    // If a selected AVIF is missing or corrupt, try this city's WebP first.
    const source = img.parentElement.querySelector('source');
    if (source && img.currentSrc.endsWith('.avif')) {
      img.addEventListener('error', fail, {once:true});
      source.remove();
      return;
    }
    const layer = img.closest('.cw-art');
    by(node, '.cw-landmark')?.remove();
    const line = by(node,'.cw-bottom');
    if (line && !line.textContent.trim()) line.innerHTML = `<span>${icon('drop',17)}湿度 ${esc(line.dataset.humidity)}</span>`;
    node.classList.add('cw-sky');
    if (art?.fallback && layer.dataset.key !== art.fallback.key) {
      layer.outerHTML = panorama(art, true);
      imageFallback(node, art);
    } else layer.remove();
  };
  img.addEventListener('error', fail, {once:true});
  if (img.isConnected && img.complete && !img.naturalWidth) fail();
}
const sceneClass = art => `cw-scene${art?.night?' is-night':''}${art?.landmark?'':' cw-sky'}`;
const landmark = art => art?.landmark ? `<span class="cw-landmark">${icon('pin',17)}${esc(art.landmark)}</span>` : '';

export function showForecastScene(root, data, index = -1) {
  const {context:c, current:now, daily} = data, hero = by(root, '[data-hero]');
  const day = daily[index], art = day ? day.art : now?.art;
  const condition = day ? day.condition : now?.condition || '天气未知';
  const title = day ? `${day.date} · 逐日预报` : `${now?.fallback?'最近预报时次':'当前模式天气'} · ${stamp(now?.valid_at)}`;
  const reading = day ? `${value(day.low,'°')} / ${value(day.high,'°')}` : value(now?.temperature,'°',1);
  const metrics = day
    ? `<span>降水${day.rain_hours < 24?'小计':''} ${value(day.rain,' mm',1)}</span><span>最大风 ${value(day.wind,' m/s',1)}</span>`
    : `<span>体感 ${value(now?.apparent_temperature,'°',1)}</span><span>湿度 ${value(now?.humidity,' %')}</span><span>风速 ${value(now?.wind_speed,' m/s',1)}</span>`;
  hero.className = `cw-hero ${sceneClass(art)}`;
  hero.innerHTML = `${panorama(art)}<div class="cw-head-copy">
    <div class="cw-location"><h2>${esc(c.city.name)}</h2>${landmark(art)}${art?.downpour ? rainSwitch() : ''}</div>
    <div class="cw-current"><strong>${reading}</strong><span>${esc(condition)}</span></div>
    <div class="cw-measure">${metrics}</div>
    <div class="cw-valid">${esc(title)} · 北京时间${day && now?'<button data-now>回到当前</button>':''}</div></div>`;
  imageFallback(hero, art);
  if (by(hero, '[data-now]')) by(hero,'[data-now]').onclick = () => showForecastScene(root, data);
  root.querySelectorAll('[data-day]').forEach(el => {
    el.setAttribute('aria-pressed',String(+el.dataset.day === index));
    el.onclick = () => {
      showForecastScene(root, data, +el.dataset.day === index && now ? -1 : +el.dataset.day);
      if (hero.getBoundingClientRect().top < 0) hero.scrollIntoView({block:'start'});
    };
  });
}

let view, request, dayTimer, openManager = false;
const live = w => w && view === w && w.root.isConnected && state.user?.id === w.owner;
const dayEnd = day => Date.parse(`${day}T00:00:00+08:00`) + 86400000;
export function takeForecast() {
  const result = request?.owner === state.user?.id ? request : null;
  request = null;
  return result;
}
export function manageCities() {
  if (live(view) && view.info) picker(view, 'watch');
  else { openManager = true; go('wall'); }
}
function preview(w, city, days = 7) {
  if (state.offline) { feedback(w, '在线预报需要登录。'); return; }
  const ref = city.id ? {city_id:city.id} : {lat:city.lat, lon:city.lon};
  request = {owner:w.owner, city, params:{...ref, days, source:'wall'}};
  w.resume = {scroll:window.scrollY, quick:!w.quick.hidden,
    picker:w.dialog.open && w.panel === 'browse', remote:w.remote, offset:by(w.dialog,'.cw-results')?.scrollTop || 0};
  w.dialog.close();
  go('forecast');
}
function feedback(w, message) {
  const el = by(w.dialog.open ? w.dialog : w.root, '[data-feedback]');
  if (el) el.textContent = message;
  else toast(message,'error');
}
function sourceText(c) {
  const source = c.source === 'Open-Meteo' ? 'Open-Meteo · GFS' : c.source;
  return c.loaded ? `${source} · ${stamp(c.valid_at) || '时次暂缺'}${c.stale?' · 上次更新':''}` : '暂无天气数据';
}
function temperatureRange(c) {
  const r = c.temperature_range;
  if (!r || !Number.isFinite(r.low) || !Number.isFinite(r.high)) {
    return {label:'', reading:c.loaded ? '温度范围暂缺' : '—', detail:c.loaded ? '温度范围暂缺，预报时次不完整' : ''};
  }
  const today = r.period === 'today';
  const label = today ? (Date.now() >= dayEnd(r.first) ? r.first.slice(5) : '今日') : '未来24小时';
  const reading = `${value(r.low,'°')} / ${value(r.high,'°')}`;
  const windowText = today ? `${r.first} 全天` : `${stamp(r.first)} 起，${r.step === 3 ? '每3小时一次' : '逐小时'}`;
  return {label, reading, detail:`${label}最低 / 最高 ${reading}（${windowText}）`};
}
function airText(c) {
  if (c.aqi === '—') return '空气质量暂无数据';
  const kind = c.aqi_kind === 'observed' ? `城市监测 · ${c.aqi_city || ''}` : '模式估算';
  return [`AQI ${c.aqi} ${c.aqi_level}`, kind, c.aqi_source, stamp(c.aqi_at),
    c.aqi_partial && '部分污染物缺测', c.aqi_stale && '上次更新'].filter(Boolean).join(' · ');
}
function cardHtml(c, i, loading) {
  const range = temperatureRange(c);
  const stateText = c.loaded ? c.condition : loading ? '更新中' : state.offline ? '离线' : '暂无数据';
  const bottom = landmark(c.art) || `<span>${icon('drop',17)}湿度 ${esc(c.humidity)}</span>`;
  const details = [c.name, `${c.temperature} ${stateText}`, range.detail, sourceText(c)].filter(Boolean).join(' · ');
  return `<li class="cw-card ${sceneClass(c.art)}" data-id="${c.id}">
    <button class="cw-main" data-act="card" data-i="${i}" aria-label="${esc(details)}，天气详情和数值预报">
      ${panorama(c.art)}<span class="cw-copy">
      <strong title="${esc(c.name)}">${esc(c.name)}</strong>
      <span class="cw-reading"><b>${temp(c.temperature)}</b><span>${esc(stateText)}</span></span>
      <span class="cw-range" title="${esc(range.detail)}">${range.label ? `<small>${range.label}</small>` : ''}${esc(range.reading)}</span>
      <span class="cw-bottom" data-humidity="${esc(c.humidity)}">${bottom}</span></span>
      ${c.stale?'<span class="cw-stale">上次更新</span>':''}</button>
    <button class="cw-star" data-act="remove" data-i="${i}" title="取消关注${esc(c.name)}" aria-label="取消关注${esc(c.name)}">${icon('star',21)}</button>
    </li>`;
}
function paint(w) {
  if (!live(w)) return;
  const {cities, cards, maximum, visible, suggestions = [], message} = w.info;
  // A page left open across Beijing midnight must not keep yesterday's "今日".
  clearTimeout(dayTimer);
  const remaining = dayEnd(w.info.today) - Date.now();
  if (visible && cities.length && !state.offline && remaining > 0) {
    dayTimer = setTimeout(() => update(w), remaining + 1000);
  }
  const n = cities.length, label = visible ? '隐藏天气墙' : '显示天气墙';
  by(w.root,'[data-bar]').innerHTML = `<div class="cw-actions"><h2>我的关注 <span>${n} / ${maximum}</span></h2>
    ${n && n < maximum?`<button class="cw-plain" data-act="directory">${icon('plus',17)}添加城市</button>`:''}</div>
    <div class="cw-views">
    ${n && visible ? `<button class="cw-plain" data-act="refresh" title="刷新天气" aria-label="刷新天气" ${w.refreshing || state.offline?'disabled':''}>${icon('refresh',17)}<span>刷新</span></button>
      <button class="cw-plain" data-act="grid" aria-label="卡片视图" aria-pressed="${!w.compact}">${icon('grid',16)}<span>卡片</span></button>
      <button class="cw-plain" data-act="list" aria-label="紧凑视图" aria-pressed="${!!w.compact}">${icon('list',17)}<span>紧凑</span></button>` : ''}
    ${iconBtn('visibility',visible?'hide':'eye',label)}</div>`;
  by(w.root,'[data-time]').textContent = dateInBeijing() + ' 北京时间';
  by(w.root,'[data-motion]').innerHTML = visible && cards.some(c => c.art?.downpour) ? rainSwitch() : '';
  by(w.root,'[data-info]').textContent = !visible ? '已暂停更新' : !n ? '关注后显示天气' : state.offline ? '离线工作台' : w.refreshing ? '正在更新' : '模式天气';
  const list = by(w.root,'.cw-cards');
  list.classList.toggle('cw-compact',!!w.compact);
  const sources = by(w.root, '.cw-sources');
  sources.hidden = !n || !visible || state.offline;
  by(w.root,'[data-feedback]').textContent = visible ? message || '' : '';
  if (!visible || !n) {
    list.innerHTML = !visible ? `<li class="cw-empty"><h2>天气墙已隐藏</h2><button data-act="visibility">${icon('eye')}显示天气墙</button></li>`
      : `<li class="cw-empty"><h2>关注常看的城市</h2><p>最多添加 6 座城市，也可以直接搜索并查看单城预报。</p>
        <button class="primary" data-act="directory">${icon('plus')}添加城市</button>
        <div class="cw-suggest">${suggestions.map((city,i)=>`<button class="cw-plain" data-act="suggest" data-i="${i}">${icon('plus',15)}${esc(city.zh)}</button>`).join('')}</div></li>`;
    sources.replaceChildren();
    return;
  }
  // Keep unchanged image nodes when one slot changes or the layout switches.
  const existing = new Map([...list.querySelectorAll('[data-id]')].map(el => [el.dataset.id, el]));
  const nodes = cards.map((card,i) => {
    const html = cardHtml(card, i, w.refreshing || w.initial);
    const old = existing.get(card.id);
    if (old?.cardHtml === html) return old;
    const t = document.createElement('template');
    t.innerHTML = html;
    const el = t.content.firstElementChild;
    el.cardHtml = html;
    imageFallback(el,card.art);
    return el;
  });
  nodes.forEach((el,i) => { if (list.children[i] !== el) list.insertBefore(el,list.children[i] || null); });
  while (list.children.length > nodes.length) list.lastElementChild.remove();
  sources.innerHTML = `<summary>数据来源与有效时间</summary>
    ${cards.map(c => `<div><b>${esc(c.name)}</b><span>${esc(sourceText(c))}<br>${esc(temperatureRange(c).detail)}</span><span>${esc(airText(c))}</span></div>`).join('')}
    <p>均为北京时间。优先显示今日最低和最高气温，全天资料不足时改用未来24小时的预报时次。图景仅作示意。手动刷新会复用近5分钟的数据。</p>`;
}

const clean = text => (text || '').normalize('NFKC').toLowerCase().replace(/[\s\-’'·]/g,'').replace(/特别行政区$|市$/,'');
const groups = {
  '全部':null,
  '省会及首府':'石家庄 太原 呼和浩特 沈阳 长春 哈尔滨 南京 杭州 合肥 福州 南昌 济南 郑州 武汉 长沙 广州 南宁 海口 成都 贵阳 昆明 拉萨 西安 兰州 西宁 银川 乌鲁木齐 台北'.split(' '),
  '直辖市':['北京','上海','天津','重庆'], '一线城市':['北京','上海','广州','深圳'],
  '旅游城市':'三亚 桂林 青岛 厦门 苏州 大连 中国香港 中国澳门 北京 上海 拉萨 杭州 重庆 西安 南京 昆明 成都 丽江 黄山 张家界 珠海 洛阳 泉州 威海 宁波 宜昌 承德 大同 景德镇 绍兴'.split(' ')
};
function point(text) {
  const m = text.trim().normalize('NFKC').match(/^([+-]?(?:\d+\.?\d*|\.\d+))(?:\s*,\s*|\s+)([+-]?(?:\d+\.?\d*|\.\d+))$/);
  if (!m) return;
  const lat = +m[1], lon = +m[2];
  if (Math.abs(lat)>90 || Math.abs(lon)>180) return false;
  return {lat,lon,zh:`${lat.toFixed(3)}°, ${lon.toFixed(3)}°`,region:'自定义'};
}
let directoryPromise;
function directory() {
  if (!directoryPromise) directoryPromise = api('/api/weather/directory').then(({cities}) =>
    cities.map(c => {
      const short = c.province.replace(/特别行政区|壮族自治区|回族自治区|维吾尔自治区|自治区|省$|市$/,'');
      const hints = [c.zh,c.zh.replace(/^中国/,''),c.en,c.aliases,c.landmark,c.province,c.province+c.zh,short+c.zh,c.region,c.code,
        ...c.aliases.split(' ')].map(clean).filter(Boolean);
      return {...c,hints};
    }).sort((a,b)=>a.zh.localeCompare(b.zh,'zh-CN'))
  ).catch(err => { directoryPromise=null; throw err; });
  return directoryPromise;
}
function localMatches(w, quick) {
  const set = w.directory, q = clean(w.query), ll = point(w.query);
  if (ll === false) return [];
  if (ll) return [set.find(c=>same(c,ll)) || ll];
  const kind = quick ? null : groups[w.group];
  const matched = set.filter(c => (quick || !w.province || c.province === w.province) &&
    (!kind || kind.includes(c.zh)) && (!q || c.hints.some(h=>h.includes(q))));
  if (q) {
    const rank = c => clean(c.zh)===q ? 0 : c.hints.includes(q) ? 1 : c.hints.some(h=>h.startsWith(q)) ? 2 : 3;
    matched.sort((a,b)=>rank(a)-rank(b));
  }
  return matched;
}
function description(city) {
  const hint = [area(city),city.landmark].filter(Boolean).join(' · ');
  return `<div class="cw-name"><div><b>${esc(city.zh)}</b> ${esc(hint)}</div><small>${esc(coords(city))}</small></div>`;
}
function rows(w, quick, remote = null) {
  const list = quick ? w.quick : by(w.dialog,'.cw-results');
  if (!list || !live(w)) return;
  if (quick) { list.hidden = false; w.input.setAttribute('aria-expanded','true'); }
  const ll = point(w.query);
  if (remote) w.remote = {query:w.query, quick, items:remote};
  if (w.remote?.query === w.query && w.remote.quick === quick) remote = w.remote.items;
  const matches = remote || localMatches(w, quick);
  const limit = quick ? 5 : w.limit;
  const visible = matches.slice(0,limit);
  if (quick) w.suggestions = visible;
  else w.matches = visible;
  const text = ll === false ? '请输入有效的纬度（−90 至 90）和经度（−180 至 180）。'
    : remote ? '地名服务没有找到匹配地点。' : '目录中没有匹配地点，请调整关键词或筛选条件。';
  const full = w.info.cities.length >= w.info.maximum;
  const html = visible.map((city, i) => {
    const known = w.info.cities.some(c=>same(c,city));
    const operation = known ? '已关注' : !quick && w.old!=null ? '选这座' : full ? '替换一座' : '添加';
    return `<div class="cw-row">${description(city)}
      <div class="cw-ops"><button data-act="peek" data-i="${i}" class="cw-plain" aria-label="查看${esc(city.zh)}预报">查看预报</button>
      <button data-act="pick" data-i="${i}" ${known?'disabled':''} aria-label="${operation} · ${esc(city.zh)}">${operation}</button></div></div>`;
  }).join('');
  list.innerHTML = `${html || `<p class="cw-none">${text}</p>`}<div class="cw-more">
    ${quick ? '<button class="cw-plain" data-act="directory">打开城市目录</button>' : matches.length>limit ?
      `<button class="cw-plain" data-act="more">显示更多 · ${limit} / ${matches.length}</button>` : ''}
    ${!state.offline && w.query.trim() && !remote && ll!==false ? `<button class="cw-plain" data-act="online">${ll?'查询坐标地名':'在线查找更多地点'}</button>` : ''}</div>`;
}
function hideQuick(w) {
  w.quick.hidden = true;
  w.input.setAttribute('aria-expanded','false');
}
async function quickLookup(w) {
  const serial = ++w.lookup;
  if (w.query !== w.input.value) w.remote = null;
  w.query = w.input.value;
  if (!w.query.trim()) { hideQuick(w); return; }
  w.directory = await directory();
  if (live(w) && !w.dialog.open && serial===w.lookup && w.box.contains(document.activeElement)) rows(w,true);
}
function modal(w,title,body,mode) {
  hideQuick(w);
  w.lookup++;
  const d = w.dialog;
  w.panel = mode;
  d.dataset.mode = mode;
  d.innerHTML = `<div class="cw-modal-head"><h2 id="cw-dialog-title">${esc(title)}</h2>
      ${iconBtn('close','close','关闭')}</div>
    <p role="alert" class="cw-error" data-feedback></p>${body}`;
  if (!d.open) d.showModal();
  else by(d,'[data-act="close"]').focus({preventScroll:true});
  d.scrollTop = 0;
}
async function picker(w, mode, old = null, restore = false) {
  const n = w.info.cities.length;
  if (!restore) {
    w.group = '全部'; w.province = ''; w.limit = 24; w.old = old;
    if (mode === 'watch' || old!=null) w.query = '';
  }
  const watch = mode === 'watch';
  const tabs = `<div class="cw-tabs">
    <button class="cw-plain" data-act="manage" aria-pressed="${watch}">我的关注 · ${n} / ${w.info.maximum}</button>
    <button class="cw-plain" data-act="directory" aria-pressed="${!watch}">城市目录</button></div>`;
  if (watch) {
    const items = w.info.cities.map((c,i)=>`<div class="cw-row"><span class="cw-num">${i+1}</span>${description(c)}
      <div class="cw-ops">${iconBtn('up','up','上移'+c.zh,i,i===0)}${iconBtn('down','lower','下移'+c.zh,i,i===n-1)}
      <button data-act="change" data-i="${i}" class="cw-plain" aria-label="替换${esc(c.zh)}">替换</button>
      ${iconBtn('remove','trash','取消关注'+c.zh,i)}</div></div>`).join('');
    modal(w,'管理城市',tabs+`<div class="cw-results">${items || '<p class="cw-none">还没有关注城市</p>'}</div>
      <div class="cw-end"><button class="primary" data-act="directory">${icon('plus',17)}${n===w.info.maximum?'查找与替换':'添加城市'}</button>
      <button data-act="close">完成</button></div>`,'watch');
    return;
  }
  modal(w, w.old==null ? '管理城市' : `替换${w.info.cities[w.old].zh}`,tabs+`
    <div class="cw-search-line"><label class="cw-field">${icon('search')}
      <input type="search" maxlength="100" autocomplete="off" value="${esc(w.query)}" aria-label="搜索目录" placeholder="城市、拼音、地标或纬度,经度"></label>
      <button data-act="locate">${icon('locate',18)}定位</button></div>
    <div class="cw-filters"><select data-group aria-label="城市类别">${Object.keys(groups).map(g=>`<option>${g}</option>`).join('')}</select>
    <select data-province aria-label="省级地区"><option value="">全部地区</option></select>
    <span class="muted">${n===w.info.maximum?'名额已满，可替换或单独查看预报':'查看预报不占关注名额'}</span></div>
    <div class="cw-results">正在读取城市目录…</div>`,'browse');
  const input = by(w.dialog,'input'), box = by(w.dialog,'.cw-results');
  const group = by(w.dialog,'[data-group]'), province = by(w.dialog,'[data-province]');
  if (!restore && !matchMedia('(max-width:640px)').matches) input.focus();
  try { w.directory = await directory(); }
  catch (err) { if (box.isConnected) box.textContent = err.message; return; }
  if (!live(w) || !box.isConnected || !w.dialog.open) return;
  const provinces = [...new Set(w.directory.map(c=>c.province))].sort((a,b)=>a.localeCompare(b,'zh-CN'));
  for (const p of provinces) province.add(new Option(p,p));
  group.value=w.group; province.value=w.province;
  const update = () => {
    w.lookup++; w.remote=null; w.query=input.value; w.group=group.value; w.province=province.value;
    w.limit=24; box.scrollTop=0; feedback(w,''); rows(w,false);
  };
  input.oninput=group.onchange=province.onchange=update;
  w.query=input.value;
  rows(w,false);
  if (restore) box.scrollTop=w.resume?.offset || w.lastOffset || 0;
}
async function online(w, locate) {
  const serial = ++w.lookup, quick = !w.dialog.open;
  const current = () => live(w) && serial===w.lookup && (quick ? !w.quick.hidden : w.dialog.open);
  let query = w.query;
  feedback(w, locate ? '正在获取当前位置…' : '正在查询地名…');
  try {
    if (locate) {
      if (!navigator.geolocation) throw Error('此浏览器不支持定位，可直接输入经纬度。');
      const pos = await new Promise((resolve,reject) => navigator.geolocation.getCurrentPosition(resolve,
        ()=>reject(Error('暂时无法定位，可直接输入经纬度。')), {timeout:9000, maximumAge:300000}));
      if (!current()) return;
      query = `${pos.coords.latitude.toFixed(5)}, ${pos.coords.longitude.toFixed(5)}`;
      w.query=by(w.dialog,'input').value=query;
      rows(w,false);
      if (state.offline) { feedback(w,''); return; }
    }
    const result=await api('/api/weather/search',{query});
    if (current()) rows(w,quick,result.cities.map((c,i)=>({...c,id:result.ids[i]})));
  } catch (err) { if (current()) feedback(w,err.message); return; }
  if (current()) feedback(w,'');
}

function confirmChange(w, candidate, slot) {
  const chosen = w.info.cities[slot];
  w.change = {candidate,slot};
  const name = candidate?.zh;
  const selection = w.info.cities.map((c,i)=>`<button class="cw-slot" data-act="slot" data-i="${i}">
    <span>${i+1}</span> ${description(c)} ${icon('swap')}</button>`).join('');
  if (!chosen) {
    modal(w,'选择要替换的城市',`<p>已关注 ${w.info.maximum} 座城市。用 <b>${esc(name)}</b> 替换其中一座。</p>
      <div class="cw-slots">${selection}</div><div class="cw-end"><button data-act="cancel">取消</button></div>`,'swap');
    return;
  }
  const title = candidate ? `用${name}替换${chosen.zh}？` : `取消关注${chosen.zh}？`;
  modal(w,title,`<p class="muted">${candidate?`更新第 ${slot+1} 个位置，其他城市的顺序保持不变。`:'以后仍可从城市目录添加。'}</p>
    <div class="cw-comparison">${description(chosen)}${candidate?icon('swap',21)+description(candidate):''}</div>
    <div class="cw-end"><button data-act="cancel">取消</button><button class="primary" data-act="apply">${candidate?'确认替换':'取消关注'}</button></div>`,'confirm');
}
function details(w,i) {
  const c=w.info.cards[i], city=w.info.cities[i];
  w.chosen={...city,id:c.id};
  modal(w,c.name,`<p class="muted">${esc([area(city),coords(city)].filter(Boolean).join(' · '))}</p>
    <div class="cw-live"><strong>${esc(c.temperature)}　${esc(c.condition)}</strong>
      <p>${esc(temperatureRange(c).detail)}</p>
      <p>湿度 ${esc(c.humidity)}　风速 ${esc(c.wind)}</p>
      <p>${esc(sourceText(c))} · 北京时间</p><p>${esc(airText(c))}</p></div>
    ${state.offline?'<p>登录后可获取在线预报。</p>':`<fieldset class="cw-days"><legend>数值预报时段</legend>
      ${[3,7,16].map(n=>`<label><input type="radio" name="days" value="${n}" ${n===7?'checked':''}>${n} 天</label>`).join('')}</fieldset>`}
    <div class="cw-end"><button data-act="close">取消</button>${state.offline?'':'<button class="primary" data-act="forecast">查看预报</button>'}</div>`,'detail');
}
async function update(w, force=false) {
  if (!live(w) || w.refreshing || w.saving || document.hidden || state.offline || !w.info?.visible || !w.info.cities.length) return;
  const revision=++w.revision;
  w.refreshing=true;
  paint(w);
  try {
    const data=await api('/api/weather',{update:true,force});
    if (!live(w) || w.revision!==revision) return;
    w.info=data;
    w.checkedAt=Date.now();
  } catch (err) {
    if (!live(w) || w.revision!==revision) return;
    w.info.message='天气更新失败，已保留关注名单。'+err.message;
  } finally {
    if (live(w) && w.revision===revision) {
      w.refreshing=false;
      paint(w);
      if (w.dialog.open && w.panel==='detail') {
        const i=w.info.cards.findIndex(c=>c.id===w.chosen.id);
        const checked=by(w.dialog,'input:checked')?.value;
        if (i>=0) {
          details(w,i);
          if (checked) by(w.dialog,`input[value="${checked}"]`).checked=true;
        }
      }
    }
  }
}
async function save(w, changes, message, keep=false) {
  if (w.saving) return;
  if (changes.cities) {
    const cities=changes.cities;
    if (cities.length>w.info.maximum || cities.some((c,i)=>cities.slice(0,i).some(other=>same(c,other)))) {
      feedback(w,'请检查关注名额和重复地点。'); return;
    }
    changes.cities=cities.map(plain);
  }
  // Supersede any older weather read. Commit the complete list in one account write.
  w.saving=true; w.revision++; w.refreshing=false;
  w.root.setAttribute('aria-busy','true');
  feedback(w,'正在保存…');
  let saved=false;
  try {
    const data=await api('/api/weather/preferences',changes);
    if (!live(w)) return;
    w.info=data;
    saved=true;
    w.dialog.close(); hideQuick(w);
    w.query=w.input.value=''; w.remote=null;
    paint(w);
    if (keep) picker(w,'watch');
    toast(message);
  } catch (err) {
    if (live(w)) {
      paint(w);
      feedback(w, '未能保存，原关注名单已保留。'+err.message);
    }
  } finally {
    w.saving=false; w.root.removeAttribute('aria-busy');
  }
  if (saved && live(w) && w.info.cards.some(c=>!c.loaded || c.stale || c.aqi_stale || c.aqi==='—')) await update(w);
}
async function action(w, el) {
  if (w.saving || !w.info) return;
  const act=el.dataset.act, i=Number(el.dataset.i), cities=[...w.info.cities];
  const quick=w.quick.contains(el);
  const city=quick?w.suggestions[i]:w.matches?.[i];
  if (act==='manage') return picker(w,'watch');
  if (act==='directory') return picker(w,'browse');
  if (act==='locate' || act==='online') return online(w,act==='locate');
  if (act==='more') { w.limit+=32; rows(w,false); return; }
  if (act==='close') return w.dialog.close();
  if (act==='card') return details(w,i);
  if (act==='peek') return preview(w,city);
  if (act==='forecast') return preview(w,w.chosen,+by(w.dialog,'input:checked').value);
  if (act==='suggest') {
    const selected=w.info.suggestions[i];
    return save(w,{cities:[selected]},'已关注'+selected.zh);
  }
  if (act==='refresh') return update(w,true);
  if (act==='visibility') return save(w,{visible:!w.info.visible},w.info.visible?'天气墙已隐藏':'已显示天气墙');
  if (act==='grid' || act==='list') { w.compact=act==='list'; paint(w); by(w.root,`[data-act="${act}"]`).focus({preventScroll:true}); return; }
  if (act==='change') return picker(w,'browse',i);
  if (act==='up' || act==='down') {
    const next=act==='up'?i-1:i+1;
    if (!cities[next]) return;
    [cities[i],cities[next]]=[cities[next],cities[i]];
    return save(w,{cities},'顺序已更新',true);
  }
  if (act==='remove' || act==='pick') {
    if (act==='pick' && (quick || w.old==null) && cities.length<w.info.maximum) {
      return save(w,{cities:[...cities,city],visible:true},'已关注'+city.zh);
    }
    w.back=w.dialog.open?w.panel:quick?'quick':null;
    w.lastOffset=by(w.dialog,'.cw-results')?.scrollTop||0;
    return act==='remove' ? confirmChange(w,null,i) : confirmChange(w,city,quick?null:w.old);
  }
  if (act==='slot') return confirmChange(w,w.change.candidate,i);
  if (act==='cancel') {
    if (w.back==='watch' || w.back==='browse') return picker(w,w.back,null,true);
    w.dialog.close();
    if (w.back==='quick') { w.input.focus(); rows(w,true); }
    return;
  }
  if (act==='apply') {
    const {slot,candidate}=w.change, old=cities[slot];
    if (candidate) cities[slot]=candidate;
    else cities.splice(slot,1);
    return save(w,{cities},candidate?`已用${candidate.zh}替换${old.zh}`:'已取消关注'+old.zh,w.back==='watch');
  }
}
document.addEventListener('visibilitychange',()=>{
  if (document.hidden || !live(view) || !view.info) return;
  if (Date.now() >= dayEnd(view.info.today) || (!view.dialog.open && Date.now()-view.checkedAt>=900000)) update(view);
});
export async function renderWeather(root) {
  const old=view?.owner===state.user.id?view:null;
  const resume=old?.resume;
  const w=view={root, owner:state.user.id, query:resume?old.query:'', compact:old?.compact, lookup:0, revision:0,
    group:resume?old.group:'全部', province:resume?old.province:'', limit:resume?old.limit:24, old:resume?old.old:null,
    checkedAt:0, resume:null, remote:resume?.remote};
  root.classList.add('cw-wall');
  root.innerHTML=`<header class="cw-heading"><div><h1>城市天气</h1>
      <div class="cw-sub"><time data-time>${dateInBeijing()} 北京时间</time> · <span data-info>正在读取关注名单</span><span data-motion></span></div></div>
    <div class="cw-tools"><div class="cw-find"><label class="cw-field">${icon('search',21)}
      <input type="search" aria-label="搜索城市、拼音、地标或坐标" placeholder="搜索城市、拼音或地标" maxlength="100" autocomplete="off"
        role="combobox" aria-haspopup="dialog" aria-expanded="false" aria-controls="cw-quick" value="${esc(w.query)}"></label>
      <div id="cw-quick" role="dialog" aria-label="地点搜索结果" hidden></div></div>
    <button data-act="manage" aria-haspopup="dialog">${icon('settings',20)}管理城市</button></div></header>
    <div class="cw-bar" data-bar></div><p class="cw-error" role="status" data-feedback></p>
    <ul class="cw-cards" aria-label="城市天气"></ul><details class="cw-sources" hidden></details>
    <dialog aria-labelledby="cw-dialog-title" class="cw-dialog"></dialog>`;
  w.dialog=by(root,'dialog'); w.quick=by(root,'#cw-quick'); w.input=by(root,'.cw-find input'); w.box=by(root,'.cw-find');
  w.info=await api('/api/weather');
  if (!live(w)) return;
  root.onclick=e=>{
    const el=e.target.closest('button[data-act]');
    if (el) action(w,el).catch(err=>feedback(w,err.message));
    else if (!w.box.contains(e.target)) hideQuick(w);
  };
  w.dialog.oncancel=e=>{if(w.saving) e.preventDefault();};
  w.input.oninput=w.input.onfocus=()=>quickLookup(w).catch(err=>feedback(w,err.message));
  w.box.onkeydown=e=>{
    if (e.key==='Escape') { w.input.focus(); w.lookup++; hideQuick(w); }
    if (e.target===w.input && !w.quick.hidden && ['ArrowDown','Enter'].includes(e.key)) {
      e.preventDefault(); by(w.quick,'button')?.focus();
    }
  };
  w.box.onfocusout=e=>{if (e.relatedTarget && !w.box.contains(e.relatedTarget)) hideQuick(w);};
  w.initial=w.info.visible && w.info.cities.length>0 && !state.offline && !document.hidden;
  paint(w);
  w.initial=false;
  if (resume?.picker) { w.lastOffset=resume.offset; await picker(w,'browse',null,true); }
  else if (resume?.quick) { w.input.focus({preventScroll:true}); await quickLookup(w); }
  else if (openManager) { openManager=false; picker(w,'watch'); }
  if (resume) window.scrollTo(0,resume.scroll);
  if (w.input.value && !resume) await quickLookup(w);
  if (w.info.cards.some(c=>!c.loaded || c.stale || c.aqi_stale || c.aqi==='—')) update(w);
  else w.checkedAt=Date.now();
}
