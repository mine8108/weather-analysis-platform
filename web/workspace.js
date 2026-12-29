import {api, state, refresh, go, esc, toast, download} from './common.js';

function storageSize(bytes){
  if(bytes<1024)return Number(bytes).toLocaleString('zh-CN')+' B';
  const [scale,unit]=bytes<1048576?[1024,'KiB']:[1048576,'MiB'];
  return (bytes/scale).toLocaleString('zh-CN',{maximumFractionDigits:3})+' '+unit;
}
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
  if(!root.isConnected)return;
  if(data.workspaceRevision!==state.revision){
    root.insertAdjacentHTML('beforeend','<div class="panel stack"><p>工作区已在其他页面变更，请先核对当前内容。</p><button data-review>查看当前工作区</button></div>');
    click(root,'[data-review]',async()=>{await refresh();if(root.isConnected)go('import');});
    return;
  }
  const request=(action,item,extra={})=>api('/api/cloud/'+action,{
    workspaceRevision:data.workspaceRevision,id:item?.id??null,revision:item?.revision??null,...extra
  });
  const save=async (name,item)=>{
    const saved=await request('save',item,{name});
    toast('已保存到云端 · 第 '+saved.revision+' 版','success');
    if(root.isConnected)await cloud(root);
  };
  root.insertAdjacentHTML('beforeend',`<div class="panel stack">
    <strong>已使用 ${storageSize(data.used)} / ${storageSize(data.quota)}</strong>
    <progress max="${Math.max(data.quota,1)}" value="${data.used}"></progress>
    ${ds?`<form class="row"><label>将当前 ${ds.rows} 条记录另存为<input required name="name" maxlength="200" value="${esc(ds.source)}"></label><button class="primary">另存为新数据集</button></form>`:
    '<p class="muted">导入数据后可保存到云端，登录时会自动打开最近保存的数据集。</p>'}</div>
    <section class="panel stack"><div class="row"><h2>已保存的数据集</h2><button data-refresh>刷新列表</button></div>
    <p class="muted">覆盖时保留最近一份旧版，两版都计入存储空间。打开上一版后可先核对，再另存或覆盖恢复。</p>
    ${data.items.map(d=>`<div class="row cloud-row"><strong>${esc(d.name)}</strong><small>第 ${esc(d.revision)} 版 · ${esc(new Date(d.updated_at).toLocaleString('zh-CN'))}</small>
      ${d.conflict?'<span class="error">云端已有新版本，请先另存工作区，再打开最新版。</span>':''}
      <button data-open>${d.conflict?'打开最新版':'打开'}</button>
      ${d.previous_name?'<button data-previous>打开上一版</button>':''}
      ${ds&&!d.conflict?'<button data-write>覆盖保存</button>':''}
      ${d.conflict?'':'<button data-delete class="danger">删除</button>'}</div>`).join('')||'<p class="muted">暂无云端数据集</p>'}
    </section>`);
  click(root,'[data-refresh]',()=>cloud(root));
  if(ds) bind(root.querySelector('form'),'submit',e=>save(e.currentTarget.elements.name.value,null));
  root.querySelectorAll('.cloud-row').forEach((row,i)=>{
    const item=data.items[i], {name,revision}=item;
    const open=async previous=>{
      const label=previous?'「'+item.previous_name+'」第 '+(revision-1)+' 版':'「'+name+'」第 '+revision+' 版';
      if(ds&&!confirm('打开'+label+'将替换当前工作区。'+
        (ds.canRemember?'可从数据检查恢复上次工作区数据一次。':'当前数据较大，替换后无法撤销，请先下载或另存。')+'确认继续？'))return;
      await request('load',item,{previous});
      await refresh();
      if(previous)toast('上一版已载入工作区，云端内容未改变。','success');
      if(root.isConnected)go('import');
    };
    click(row,'[data-open]',()=>open(false));
    if(item.previous_name)click(row,'[data-previous]',()=>open(true));
    if(item.conflict)return;
    if(ds)click(row,'[data-write]',async()=>{
      if(confirm('用工作区的 '+ds.rows+' 条记录覆盖「'+name+'」第 '+revision+' 版？当前云端版本将成为上一版，此前的旧版将被替换。'))await save(name,item);
    });
    click(row,'[data-delete]',async()=>{
      if(!confirm('永久删除云端数据「'+name+'」第 '+revision+' 版和保留的上一版？此操作无法撤销。'))return;
      await request('delete',item);
      if(root.isConnected)await cloud(root);
    });
  });
}
export async function manual(root){
  const chapters=await api('/api/manual');
  if(!root.isConnected)return;
  if(!chapters.length)throw new Error('未能读取手册，请重新加载。');
  root.classList.add('stack');
  root.innerHTML=`<h1>用户手册</h1>
    <div class="panel row"><label>章节<select>${chapters.map((ch,i)=>`<option value="${i}">${i+1}. ${esc(ch.name)}</option>`).join('')}</select></label>
    <button>下载 HTML 手册</button></div>
    <nav class="manual-shortcuts" aria-label="手册快捷入口">
      <a href="#manual/ch-1">首次使用 · 模板练习</a>
      <a href="#manual/ch-13">排障 · 按现象查找</a>
    </nav>
    <article class="panel article"></article>`;
  const select=root.querySelector('select');
  const article=root.querySelector('article');
  function show(){
    const index=Number(location.hash.match(/^#manual\/ch-(\d+)$/)?.[1])-1;
    select.selectedIndex=chapters[index]?index:0;
    const ch=chapters[select.selectedIndex];
    article.innerHTML=`<h2>${esc(ch.name)}</h2>`+ch.html;
    // The downloaded HTML uses native fragments. The workbench shares its hash with other modules.
    for(const link of article.querySelectorAll('a[href^="#ch-"]')){
      link.setAttribute('href','#manual/'+link.getAttribute('href').slice(1));
    }
    window.scrollTo(0,0);
  }
  root.addEventListener('chapter-change',()=>{
    show();
    select.focus({preventScroll:true});
  });
  root.classList.add('manual-view');
  show();
  select.onchange=()=>go('manual/ch-'+(select.selectedIndex+1));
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
      const fields=[['storage_quota_bytes','存储配额（MiB）',102400],['vision_calls_per_day','每日读图次数',200],
        ['vision_tokens_per_day','每日读图 token',100000000],['outbound_calls_per_day','每日外部请求次数',100000]];
      limits.innerHTML=`<form class="stack"><p>存储已用 ${storageSize(used)} · 今日读图 ${v.calls||0} 次 · 已计入 ${v.total_tokens||0} token · 预留 ${v.reserved_tokens||0} token</p>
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
