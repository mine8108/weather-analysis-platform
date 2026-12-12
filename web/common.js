// Supabase credentials stay on the server. State contains only the public summary.
// Community Cloud filters incoming cookies. Keep its opaque handle in this tab
// only, outside URLs, DOM, local storage and the application's shared state.
export const embedded = location.pathname.endsWith('/workbench/');
let tabSession = '';
if (window.top !== window && window.top.location.origin !== location.origin) {
  throw Error('请从工作台原网址访问。');
}
window.addEventListener('pagehide',event=>{
  if(!tabSession || event.persisted)return;
  const body=JSON.stringify({method:'POST',path:'/api/logout',session:tabSession,body:{}});
  tabSession='';
  fetch('rpc',{method:'POST',body,headers:{'Content-Type':'application/json'},
    keepalive:true,redirect:'error'}).catch(()=>{});
});
export const state = {user:null, dateRange:null, dataset:null, history:[]};
export const esc = x => String(x ?? '').replace(/[&<>"']/g, ch =>
  ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'})[ch]);
let timer;
export function toast(message, type='info') {
  const box=document.querySelector('#notice');
  box.textContent=message; box.dataset.type=type; box.hidden=false;
  clearTimeout(timer); timer=setTimeout(()=>{box.hidden=true;},type==='error'?6500:3400);
}
async function cloudRequest(path, body, post, form) {
  const message={path,method:post?'POST':'GET',session:tabSession};
  const options={method:'POST',credentials:'same-origin',cache:'no-store',redirect:'error'};
  if (form) {
    const fields=new FormData();
    fields.set('_message',JSON.stringify(message));
    for (const [name,value] of body) if(name!=='_message')fields.append(name,value);
    options.body=fields;
  } else {
    options.headers={'Content-Type':'application/json'};
    options.body=JSON.stringify({...message,body});
  }
  const response=await fetch('rpc',options);
  if(!response.ok || !response.headers.get('content-type')?.startsWith('application/json'))return response;
  const packet=await response.json();
  if ('session' in packet && tabSession===message.session)tabSession=packet.session;
  return {status:packet.status,ok:packet.status===200,json:async()=>packet.data};
}
async function request(path, body) {
  if(!path.startsWith('/api/')) throw Error('无效接口');
  const post=body!==undefined, form=body instanceof FormData;
  const headers={'X-Weather-Request':'1'};
  if (post && !form) headers['Content-Type']='application/json';
  let response;
  try {
    response=embedded ? await cloudRequest(path,body,post,form) : await fetch('.'+path,{method:post?'POST':'GET', headers, credentials:'same-origin',
      cache:'no-store', body:post ? (form?body:JSON.stringify(body)) : undefined});
  } catch { throw Error('无法连接气象服务，请检查网络。'); }
  if (!response.ok) {
    const data=await response.json().catch(()=>({}));
    if(response.status===401 && state.user && path!=='/api/login') location.replace('./');
    throw Error(data.error || (response.status===413?'上传内容超过大小限制。':'请求失败，请稍后重试。'));
  }
  return response;
}
export const api=async(path,body)=>(await request(path,body)).json();
export const imageBlob=async path=>(await request(path)).blob();
export async function download(path, body, fallback='气象数据.csv'){
  const r=await request(path,body), a=document.createElement('a');
  const name=r.headers.get('content-disposition')?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  a.download=name ? decodeURIComponent(name) : fallback;
  a.href=URL.createObjectURL(await r.blob()); document.body.append(a); a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}
export async function refresh(){
  const data=await api('/api/session');
  if(data.revision!==state.revision || data.user?.id!==state.user?.id) state.dateRange=null;
  Object.assign(state,data);
  document.dispatchEvent(new Event('session-refresh'));
  return state;
}
export function go(page){
  if(location.hash==='#'+page) window.dispatchEvent(new Event('hashchange'));
  else location.hash=page;
}
export function table(rows, maxRows=100){
  if(!Array.isArray(rows)||!rows.length)return '<p class="muted">暂无记录</p>';
  const keys=Object.keys(rows[0]);
  const text=v=>v===null||v===undefined?'—':esc(v);
  return '<div class="table-wrap"><table><thead><tr>'+keys.map(k=>'<th>'+esc(k)+'</th>').join('')+
    '</tr></thead><tbody>'+rows.slice(0,maxRows).map(row=>'<tr>'+keys.map(k=>'<td>'+text(row[k])+'</td>').join('')+'</tr>').join('')+
    '</tbody></table></div>'+(rows.length>maxRows?'<p class="muted">已显示前 '+maxRows+' 条，共 '+rows.length+' 条。</p>':'');
}
let plotly;
async function saveInteractiveFigure(snapshot, title, dark) {
  // Embed our installed Plotly build only on demand. The saved document needs no network.
  const response=await fetch('api/plotly.js', {cache:'force-cache'});
  if(!response.ok) throw Error('无法取得图表组件，请稍后重试。');
  const bundle=(await response.text()).replace(/<\/script/gi,'<\\/script');
  const nonce=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
  const html=[
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
    `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src data: blob:; base-uri 'none'">`,
    '<meta name="viewport" content="width=device-width,initial-scale=1">',
    `<title>${esc(title)}</title></head><body style="margin:0;background:${dark?'#131c2c':'white'}">`,
    '<div id="chart"></div><script id="snapshot" type="application/json">',
    snapshot.replaceAll('<','\\u003c'), '</script>',
    `<script nonce="${nonce}">`, bundle, '\n</script>',
    `<script nonce="${nonce}">const {data,layout}=JSON.parse(document.getElementById('snapshot').textContent);
       Plotly.newPlot('chart', data, layout, {responsive:true,displaylogo:false});</script></body></html>`
  ];
  const a=document.createElement('a');
  a.download=title.replace(/[\\/:*?"<>|\u0000-\u001F]/g,'_').slice(0,75)+'.html';
  a.href=URL.createObjectURL(new Blob(html,{type:'text/html;charset=utf-8'}));
  document.body.append(a); a.click(); a.remove();
  setTimeout(()=>URL.revokeObjectURL(a.href),30000);
}

export async function plot(el, figure){
  if(!plotly) plotly=new Promise((resolve,reject)=>{
    const script=document.createElement('script');script.src='api/plotly.js';
    script.onload=()=>resolve(window.Plotly);
    script.onerror=()=>{plotly=null;reject(Error('图表组件加载失败，请重试。'));};
    document.head.append(script);
  });
  const [lib]=await Promise.all([plotly, document.fonts.ready]);
  if(!el?.isConnected)return;
  const {data,layout={}}=typeof figure==='string'?JSON.parse(figure):figure;
  const family=getComputedStyle(document.documentElement).getPropertyValue('--ui').trim().replaceAll('"','');
  layout.font={...layout.font,family};
  const snapshot=JSON.stringify({data,layout});
  const title=String(layout?.title?.text || layout?.title || '气象图表');
  const dark=document.documentElement.dataset.theme==='dark';
  let surface=el.querySelector(':scope > .plot-surface');
  if(!surface){
    surface=document.createElement('div');
    surface.className='plot-surface';
    el.replaceChildren(surface);
  }
  el.querySelector(':scope > .plot-download')?.remove();
  const button=document.createElement('button');
  button.type='button';button.className='plot-download';button.disabled=true;
  button.textContent='导出 HTML';
  button.title='保存可离线打开的交互图表';
  button.onclick=async()=>{
    button.disabled=true;
    try { await saveInteractiveFigure(snapshot,title,dark); }
    catch(e) { toast(e.message,'error'); }
    finally { button.disabled=false; }
  };
  el.append(button);
  const graph=await lib.react(surface,data,{...layout,autosize:true,width:undefined},
    {responsive:true,displaylogo:false,displayModeBar:'hover',
      scrollZoom:false,modeBarButtonsToRemove:['sendDataToCloud']});
  button.disabled=false;
  return graph;
}
