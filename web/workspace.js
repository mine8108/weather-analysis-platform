import {api, state, refresh, go, esc, toast, download} from './common.js';

const mb = n => (Number(n)/1048576).toLocaleString('zh-CN',{maximumFractionDigits:3})+' MB';
function bind(el, event, fn){
  el.addEventListener(event,async e=>{
    if(event==='submit')e.preventDefault();
    const button=e.submitter || (el.tagName==='BUTTON'?el:null);
    if(button) button.disabled=true;
    try{await fn(e);}catch(exc){toast(exc.message,'error');}
    finally{if(button) button.disabled=false;}
  });
}
const click=(root,selector,fn)=>bind(root.querySelector(selector),'click',fn);
const action=(name,data={})=>api('/api/admin/'+name,data);
export async function cloud(root){
  root.classList.add('stack');
  root.innerHTML='<h1>我的数据集</h1>';
  if(state.offline){
    root.insertAdjacentHTML('beforeend','<div class="panel stack"><p>本地离线会话不会上传数据。请在退出前下载需要保留的文件。</p><div><button class="primary">前往报告导出</button></div></div>');
    click(root,'button',()=>go('export'));return;
  }
  const data=await api('/api/cloud'), ds=state.dataset;
  const save=async (name,id)=>{
    await api('/api/cloud/save',{name,id});
    toast('已保存到云端。','success');await cloud(root);
  };
  root.insertAdjacentHTML('beforeend',`<div class="panel stack">
    <strong>已使用 ${mb(data.used)} / ${mb(data.quota)}</strong>
    <progress max="${Math.max(data.quota,1)}" value="${data.used}"></progress>
    ${ds?`<form class="row"><label>将当前 ${ds.rows} 条记录另存为<input required name="name" maxlength="200" value="${esc(ds.source)}"></label><button class="primary">保存到云端</button></form>`:
    '<p class="muted">导入数据后可保存到云端，登录时会自动打开最近保存的数据集。</p>'}</div>
    <section class="panel stack"><h2>已保存的数据集</h2>
    ${data.items.map(d=>`<div class="row cloud-row"><strong>${esc(d.name)}</strong><small>${esc(new Date(d.updated_at).toLocaleString('zh-CN'))}</small>
      <button data-open>打开</button>${ds?'<button data-write>覆盖保存</button>':''}<button data-delete class="danger">删除</button></div>`).join('')||'<p class="muted">暂无云端数据集</p>'}
    </section>`);
  if(ds) bind(root.querySelector('form'),'submit',e=>save(e.currentTarget.elements.name.value,null));
  root.querySelectorAll('.cloud-row').forEach((row,i)=>{
    const {id,name}=data.items[i];
    click(row,'[data-open]',async()=>{
      if(ds&&!confirm('打开云端数据将替换当前工作区，确认继续？'))return;
      await api('/api/cloud/load',{id});await refresh();go('import');
    });
    if(ds)click(row,'[data-write]',async()=>{if(confirm('用当前数据覆盖「'+name+'」？'))await save(name,id);});
    click(row,'[data-delete]',async()=>{
      if(!confirm('永久删除云端数据「'+name+'」？此操作无法撤销。'))return;
      await api('/api/cloud/delete',{id});await cloud(root);
    });
  });
}
export async function manual(root){
  const chapters=await api('/api/manual');
  root.classList.add('stack');
  root.innerHTML=`<h1>用户手册</h1>
    <div class="panel row"><label>章节<select>${chapters.map((ch,i)=>`<option value="${i}">${i+1}. ${esc(ch.name)}</option>`).join('')}</select></label>
    <button>下载 HTML 手册</button></div>
    <p class="muted">宽屏从顶部切换模块，点右上角账户可查看我的数据集。窄屏用左上角菜单打开侧栏。天气墙和主题开关在顶部，预警阈值在可视化分析页。</p>
    <article class="panel article"></article>`;
  const select=root.querySelector('select');
  function show(){
    const ch=chapters[select.selectedIndex];
    root.querySelector('article').innerHTML=`<h2>${esc(ch.name)}</h2>`+ch.html;
  }
  show();select.onchange=show;
  click(root,'button',()=>download('/api/manual.html'));
}

export async function admin(root){
  root.classList.add('stack');
  root.innerHTML='<h1>系统管理</h1>';
  if(state.offline || !state.adminAvailable){
    root.insertAdjacentHTML('beforeend',`<div class="panel">${state.offline?'离线模式不连接生产管理服务，请先退出离线模式。':'服务端尚未配置管理密码和服务密钥。'}</div>`);
    return;
  }
  const unlock=()=>{
    root.innerHTML=`<h1>系统管理</h1><form class="panel stack">
      <label>管理密码<input type="password" autocomplete="current-password" required maxlength="512"></label>
      <button class="primary">解锁并检查数据库权限</button><p class="muted">解锁后 10 分钟自动失效。</p></form>`;
    bind(root.querySelector('form'),'submit',async()=>{
      const field=root.querySelector('input'),password=field.value;field.value='';
      const info=await action('unlock',{password});
      state.admin=true;await show(info);
    });
  };
  const show=async info=>{
    const expiry=setTimeout(()=>{
      if(root.isConnected){state.admin=false;unlock();}
    },info.seconds*1000);
    root.innerHTML=`<div class="row"><h1>系统管理</h1><button data-lock>锁定</button></div>
    <p>数据库权限自检通过 · ${esc(info.version)}</p>
    <section class="panel stack"><h2>邀请码</h2>
      <div class="row"><label>数量<input id="count" type="number" min="1" max="50" value="5"></label>
      <button data-generate class="primary">生成邀请码</button><button data-revoke class="danger">作废全部未使用邀请码</button></div>
      <p class="muted">每个邀请码仅显示一次，7 天内有效。</p><textarea hidden readonly rows="6" aria-label="生成的邀请码"></textarea></section>
    <section class="panel stack"><h2>用户配额</h2><label>选择用户<select>${info.users.map(u=>`<option value="${esc(u.id)}">${esc(u.email)} · ${esc(u.id.slice(0,8))}</option>`).join('')}</select></label>
    <div id="limits"></div></section>`;
    const text=root.querySelector('textarea'),users=root.querySelector('select');
    click(root,'[data-lock]',async()=>{await action('lock');clearTimeout(expiry);state.admin=false;unlock();});
    click(root,'[data-generate]',async()=>{
      const r=await action('generate',{count:root.querySelector('#count').valueAsNumber});
      text.value=r.codes.join('\n');text.hidden=false;text.select();
      if(r.warning)toast(r.warning,'error');
    });
    click(root,'[data-revoke]',async()=>{
      if(!confirm('确认作废全部未使用邀请码？此操作无法撤销。'))return;
      const r=await action('revoke');text.hidden=true;text.value='';toast(r.warning||'未使用邀请码已作废。');
    });
    const limits=root.querySelector('#limits');
    const load=async()=>{
      const id=users.value;
      if(!id){limits.textContent='暂无用户';return;}
      limits.textContent='正在核对用量…';
      const {profile:p,used,vision:v}=await action('usage',{id});
      if(users.value!==id||!root.isConnected)return;
      const fields=[['storage_quota_bytes','存储配额（MB）',102400],['vision_calls_per_day','每日读图次数',200],
        ['vision_tokens_per_day','每日读图 token',100000000],['outbound_calls_per_day','每日外部请求次数',100000]];
      limits.innerHTML=`<form class="stack"><p>存储已用 ${mb(used)} · 今日读图 ${v.calls||0} 次 · 已计入 ${v.total_tokens||0} token · 预留 ${v.reserved_tokens||0} token</p>
      <div class="grid">${fields.map(([key,label,max],i)=>`<label>${label}<input name="${key}" type="number" required min="0" max="${max}" step="${i?'1':'any'}" value="${i?p[key]:p[key]/1048576}"></label>`).join('')}</div>
      <div><button class="primary">保存已调整的配额</button></div></form>`;
      bind(limits.querySelector('form'),'submit',async e=>{
        const values={},data=new FormData(e.currentTarget);
        for(const [key] of fields){
          const amount=Math.round(Number(data.get(key))*(key==='storage_quota_bytes'?1048576:1));
          if(p[key]!==amount)values[key]=amount;
        }
        if(users.value!==id||!Object.keys(values).length)return;
        const r=await action('quota',{id,limits:values});toast(r.warning||'配额已更新。');await load();
      });
    };
    bind(users,'change',load);await load();
  };
  if(!state.admin){unlock();return;}
  try{await show(await action('users'));}catch{state.admin=false;unlock();}
}
