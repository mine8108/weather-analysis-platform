import {api, state, esc, refresh, go, toast, embedded} from './common.js';

const root=document.querySelector('#app');
performance.mark('workbench-script');
// These files style signed-in views only. Keep the shell's final layout overrides last.
const styles=new Map();
function viewStyles(file) {
  if(!styles.has(file)){
    const template=document.getElementById('view-styles').content;
    const sheet=template.querySelector(`link[data-module="${file}"]`);
    if(!sheet)return;
    const link=sheet.cloneNode(true);
    styles.set(file,new Promise((resolve,reject)=>{
      link.onload=resolve;
      link.onerror=()=>{
        link.remove();
        styles.delete(file);
        reject(Error('页面样式加载失败，请重试。'));
      };
    }));
    document.getElementById('shell-layout').before(link);
  }
  return styles.get(file);
}
let openThresholds=false;
const paths={
  wall:'M6 18a4.5 4.5 0 0 1-.4-9 6.8 6.8 0 0 1 13 1.2A4 4 0 1 1 18 18Z',
  import:'M6 18a4.5 4.5 0 0 1-.4-9 6.8 6.8 0 0 1 13 1.2A4 4 0 0 1 18 18M12 20v-9m-3.6 3.6L12 11l3.6 3.6',
  charts:'M2 20h20M5 19v-7m7 7V5m7 14V9',
  forecast:'M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5',
  vision:'M4 3h16q2 0 2 2v14q0 2-2 2H4q-2 0-2-2V5q0-2 2-2ZM3 19l7-7 4 4 4-4 4 4M7 8a1.5 1.5 0 1 0 3 0 1.5 1.5 0 0 0-3 0',
  export:'M6 2h8l6 6v12q0 2-2 2H6q-2 0-2-2V4q0-2 2-2Zm8 0v6h6m-12 5h8m-8 4h6',
  codec:'M7 6l-6 6 6 6M17 6l6 6-6 6M14 3l-4 18',
  cloud:'M2 6a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2Zm1 4h18',
  manual:'M12 5Q7 2 2 4v16q5-2 10 1 5-3 10-1V4q-5-2-10 1v16',
  admin:'M10 2h4l.6 2.1 2.4 1.4 2.2-.6 2 3.4-1.6 1.6v4.2l1.6 1.6-2 3.4-2.2-.6-2.4 1.4L14 22h-4l-.6-2.1L7 18.5l-2.2.6-2-3.4 1.6-1.6V9.9L2.8 8.3l2-3.4 2.2.6 2.4-1.4ZM9 12a3 3 0 1 0 6 0 3 3 0 1 0-6 0',
  settings:'M10 2h4l.7 2.5 2.1.9 2.2-1.2 2.8 2.9-1.2 2.1.9 2.1 2.1.7v3l-2.1.7-.9 2.1 1.2 2.1-2.8 2.8-2.2-1.2-2.1.9L14 25h-4l-.7-2.6-2.1-.9L5 22.7l-2.8-2.8 1.2-2.1-.9-2.1L.4 15v-3l2.1-.7.9-2.1-1.2-2.1L5 4.2l2.2 1.2 2.1-.9Zm-2 11.5a4 4 0 1 0 8 0 4 4 0 1 0-8 0',
  moon:'M21 14a9.5 9.5 0 0 1-11-12 10 10 0 1 0 11 12Z',
  sun:'M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5M7 12a5 5 0 1 0 10 0 5 5 0 1 0-10 0',
  user:'M8 7a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21v-2a8 6 0 0 1 16 0v2',
  exit:'M11 3H4q-2 0-2 2v14q0 2 2 2h7M9 12h13l-5-5m5 5-5 5',
  menu:'M3 5h18M3 12h18M3 19h18',
  close:'M5 5l14 14m0-14L5 19',
  down:'M6 9l6 6 6-6'
};
const icon=k=>`<svg class="symbol" aria-hidden="true" viewBox="0 0 24 ${k==='settings'?27:24}"><path d="${paths[k]}"/></svg>`;
const pages={
  wall:['天气墙','city-wall','renderWeather'],
  import:['数据导入','observations','renderImport'],charts:['可视化分析','observations','renderCharts'],
  forecast:['数值预报','forecast','renderForecast'],vision:['AI 读图解析','vision','renderVision'],
  export:['报告导出','observations','renderExport'],codec:['报文解码','vision','renderCodec'],
  cloud:['我的数据集','workspace','cloud'],manual:['用户手册','workspace','manual'],
  admin:['系统管理','workspace','admin']
};
const brand=`<div class="brand"><img src="static/weather/brand-cloud.png" width="42" height="42" alt="">气象分析工作台</div>`;
const sectionLinks=keys=>keys.map(key=>`<a href="#${key}" data-page="${key}">${icon(key)}${pages[key][0]}</a>`).join('');
const $=selector=>root.querySelector(selector);
const notify=e=>toast(e.message,'error');
function on(selector, fn) {
  const el=$(selector);
  if(el)el.onclick=async e=>{try{await fn(e);}catch(err){notify(err);}};
}
function login(register=false){
  document.title='登录 · 气象分析工作台';
  root.innerHTML=`<main class="gate"><div class="glass login stack">${brand}
    <div class="tabs"><button class="${register?'':'active'}" id="login">登录</button><button class="${register?'active':''}" id="register">邀请码注册</button></div>
    <form class="stack"><label>邮箱<input name="email" type="email" autocomplete="username" required maxlength="254" placeholder="you@example.com"></label>
    <label>密码<input name="password" type="password" autocomplete="${register?'new-password':'current-password'}" required minlength="8" maxlength="512" placeholder="至少 8 位"></label>
    ${register?'<label>邀请码<input name="code" required maxlength="128" placeholder="向管理员索取"></label>':''}
    <button class="${state.configured?'primary':''}" type="submit" ${state.configured?'':'disabled'}>${register?'注册并登录':'进入工作台'}</button></form>
    ${state.configured?'':'<p class="muted">本机还未配置 Supabase，暂时无法使用云端账号。</p>'}
    ${embedded?'<small class="muted">刷新或关闭此页会退出登录，请及时保存数据。</small>':''}
    ${state.previewEnabled?`<button id="offline" class="${state.configured?'':'primary'}">打开本地离线工作台</button>`:''}
    <a href="#admin" class="subtle">系统管理</a></div></main>`;
  on('#login',()=>login());on('#register',()=>login(true));
  on('#offline',async()=>{await api('/api/offline',{});history.replaceState(null,'','./#wall');await mount();});
  $('form').onsubmit=async e=>{
    e.preventDefault();
    const form=e.currentTarget,btn=form.querySelector('button');
    try{btn.disabled=true;await api('/api/login',{...Object.fromEntries(new FormData(form)),register});history.replaceState(null,'','./#wall');await mount();}
    catch(err){notify(err);}finally{btn.disabled=false;}
  };
}
function summary(){
  const info=$('#dataset');
  if(!info)return;
  info.textContent=state.dataset?state.dataset.source+' · '+state.dataset.rows.toLocaleString('zh-CN')+' 条':'尚未导入数据';
  info.closest('a').title=info.textContent+' · 管理我的数据集';
  const copy=$('#dataset-status');if(copy)copy.textContent=info.textContent;
  document.documentElement.dataset.theme=state.theme;
  $('#theme').innerHTML=icon(state.theme==='dark'?'sun':'moon');
}
document.addEventListener('session-refresh',summary);
// Move the same links between the wide header and native modal drawer.
// Resizing must not re-render a page, lose an upload, or rerun any API call.
function setupNavigation(){
  const drawer=$('#drawer'),menu=$('#menu'),account=$('#account'),bar=$('.bar');
  const primary=$('#primary'),secondary=$('#workspace-links');
  const narrow=matchMedia('(max-width: 960px)');
  function placeLinks(){
    const focus=document.activeElement;
    account.open=false;
    if(narrow.matches){
      drawer.append(primary,secondary);
      if(drawer.contains(focus)||account.contains(focus))menu.focus();
    }else{
      drawer.close();
      bar.querySelector('.controls').before(primary);
      account.append(secondary);
      if(focus===menu || focus===$('#close-drawer'))primary.querySelector('[aria-current]')?.focus();
    }
  }
  placeLinks();
  narrow.addEventListener('change',placeLinks);
  on('#menu',()=>{drawer.showModal();menu.setAttribute('aria-expanded','true');});
  drawer.onclose=()=>menu.setAttribute('aria-expanded','false');
  on('#close-drawer',()=>drawer.close());
  drawer.onclick=e=>{
    if(e.target!==drawer)return;
    const r=drawer.getBoundingClientRect();
    if(e.clientX<r.left || e.clientX>r.right || e.clientY<r.top || e.clientY>r.bottom)drawer.close();
  };
  document.addEventListener('click',e=>{
    if(e.target.closest('a[href^="#"]'))drawer.close();
    if(!account.contains(e.target)||e.target.closest('a'))account.open=false;
  });
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape' && account.open){
      account.open=false;
      account.querySelector('summary').focus();
    }
  });
  account.onfocusout=e=>{
    if(e.relatedTarget && !account.contains(e.relatedTarget))account.open=false;
  };
}

async function shell(){
  const user=esc(state.user.email);
  root.innerHTML=`<div class="shell">
  <header class="bar">
  <button id="menu" aria-label="展开导航" aria-expanded="false" aria-controls="drawer" aria-haspopup="dialog">${icon('menu')}</button>
  ${brand}
  <a href="#cloud" class="dataset" aria-label="管理我的数据集">${icon('cloud')}<span id="dataset"></span></a>
  <div class="controls">
    <button id="theme" aria-label="切换明暗主题" title="切换明暗主题"></button>
    <button id="settings" aria-label="设置" title="设置">${icon('settings')}</button>
    <details id="account">
      <summary aria-label="账户和更多功能" title="${user}"><span class="avatar">${icon('user')}</span><span class="username">${user}</span>${icon('down')}</summary>
      <div id="workspace-links">
        <div class="account-name">${icon('user')}<span>${user}</span></div>
        <div id="dataset-status" class="muted"></div>
        <nav aria-label="个人与管理">${sectionLinks(['cloud','manual','admin'])}</nav>
        <button id="logout">${icon('exit')}退出登录</button>
      </div>
    </details>
  </div></header>
  <nav id="primary" aria-label="工作台模块">${sectionLinks(['wall','forecast','charts','import','vision','codec','export'])}</nav>
  <div class="stage">
    <main id="content"></main>
    <footer>气象分析结果供学习参考，请以气象部门发布的预报为准。</footer>
  </div></div>
  <dialog id="drawer" aria-label="工作台导航">
    <div class="drawer-heading">${brand}<button id="close-drawer" aria-label="关闭导航">${icon('close')}</button></div>
  </dialog>
  <dialog id="preferences"><form method="dialog" class="stack"><h2>工作台设置</h2>
  <button id="manage-cities" type="button">管理天气墙城市</button>
  <button id="clear" type="button">重置当前模块</button><button id="threshold-link" type="button">调整预警阈值</button>
  ${state.diagnosticsAvailable?'<label class="row"><input type="checkbox" id="diagnostics">在报错时显示异常类型</label>':''}
  <button value="close">关闭</button></form></dialog>`;
  setupNavigation();
  summary();
  const debug=$('#diagnostics');
  if(debug){
    debug.checked=state.diagnostics;
    debug.onchange=async()=>{
      try{state.diagnostics=(await api('/api/diagnostics',{enabled:debug.checked})).diagnostics;}
      catch(e){debug.checked=state.diagnostics;notify(e);}
    };
  }
  on('#logout',async()=>{await api('/api/logout',{});location.replace('./');});
  on('#theme',async()=>{
    const theme=state.theme==='dark'?'light':'dark';
    await api('/api/theme',{theme}); state.theme=theme;summary();
    if(['charts','forecast'].includes(route()))await render();
  });
  on('#settings',()=>{$('#clear').disabled=['wall','cloud','manual','admin'].includes(route());$('#preferences').showModal();});
  on('#clear',async()=>{
    const tab=route(), dialog=$('#preferences'), button=$('#clear');
    if(!confirm('清除「'+pages[tab][0]+'」的会话数据？云端记录不受影响。'))return;
    button.disabled=true;
    try{
      await api('/api/reset',{tab});
      dialog.close();
      document.dispatchEvent(new CustomEvent('module-reset',{detail:tab}));
      // refresh clears shared date filters only when the underlying dataset changes.
      await refresh();
      if(route()===tab || tab==='import')await render();
    }finally{button.disabled=['wall','cloud','manual','admin'].includes(route());}
  });
  on('#threshold-link',()=>{$('#preferences').close();openThresholds=true;go('charts');});
  on('#manage-cities',async()=>{
    $('#preferences').close();
    (await import('./city-wall.js')).manageCities();
  });
}
function route(){
  if(/^#manual\/ch-\d+$/.test(location.hash))return 'manual';
  const page=location.hash.slice(1);
  return Object.hasOwn(pages,page)?page:'wall';
}
async function render(){
  const page=route();
  if(!state.user){
    if(page!=='admin'){login();return;}
    root.innerHTML=`<main class="gate"><div class="glass login stack">${brand}<div id="content"></div><a href="#import">返回登录</a></div></main>`;
  }else if(!$('#content'))await shell();
  const [label,file,fn]=pages[page];
  document.title=label+' · 气象分析工作台';
  if($('#drawer')?.open)$('#drawer').close();
  if($('#account'))$('#account').open=false;
  if(page==='manual' && mainManualChapter())return;
  if($('.shell'))$('.shell').dataset.section=page;
  root.querySelectorAll('[data-page]').forEach(a=>{if(a.dataset.page===page)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
  const main=$('#content'),node=document.createElement('div');
  if(window.Plotly)main.querySelectorAll('.js-plotly-plot').forEach(el=>window.Plotly.purge(el));
  main.replaceChildren(node);node.className='view';node.textContent='正在加载…';
  window.scrollTo(0,0);
  try{
    const [module]=await Promise.all([import(`./${file}.js`),viewStyles(file)]);
    if(!node.isConnected)return;
    node.replaceChildren();await module[fn](node);
    if(page==='charts'&&openThresholds&&node.isConnected){
      openThresholds=false;
      const settings=node.querySelector('[data-threshold]')?.closest('details');
      if(settings){settings.open=true;settings.scrollIntoView({block:'start'});}
    }
  }catch(err){
    node.innerHTML=`<div class="panel stack"><p class="error">${esc(err.message)}</p><button>重新加载</button></div>`;
    node.querySelector('button').onclick=render;
  }
}
function mainManualChapter(){
  const manual=$('#content .manual-view');
  if(!manual)return false;
  manual.dispatchEvent(new Event('chapter-change'));
  return true;
}
async function mount(){
  const first=!!root.querySelector('.boot');
  await refresh();
  if(first)performance.mark('workbench-session');
  if(state.user)await shell();
  await render();
  if(first)performance.mark('workbench-ready');
}
window.addEventListener('hashchange',()=>render().catch(notify));
mount().catch(e=>{root.innerHTML=`<div class="gate"><div class="glass login"><h1>气象分析工作台</h1><p>${esc(e.message)}</p><a href="./">重新连接</a></div></div>`;});
