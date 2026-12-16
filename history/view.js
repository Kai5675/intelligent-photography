'use strict';
const $ = s => document.querySelector(s);
const page = $('#page'), picker = $('#experiments');
const escapeText = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const stops = {BUDGET_EXHAUSTED:'动作预算耗尽', BASIC_COMPOSITION_SATISFIED:'二维构图达标', SEMANTIC_TASK_SATISFIED:'语义与构图达标'};
const ends = e => stops[e.stop] || escapeText(e.stop);
const badge = (text,style='') => `<span class="tag ${style}">${escapeText(text)}</span>`;
const stat = (name,value) => `<div><small>${name}</small><b>${value}</b></div>`;
const ab = ['basic-ab','coach-ab','semantic-ab'];
const roundName = (i,n) => i===0?'起点':`第 ${i} 轮${i===n-1?' · 最终':''}`;
const az = f => f.pose ? f.pose.azimuth.toFixed(3)+'°':'未记录';
const err = f => f.error.map(n=>(100*n).toFixed(2)).join(' / ');
const moves = e => e.frames.slice(1).map(f=>escapeText(f.action)).join(' → ');
const isBudget = e => e.stop==='BUDGET_EXHAUSTED';
function photo(path,title,note='',active=false){
  return `<figure><figcaption class="${active?'accent':''}">${escapeText(title)}<small>${escapeText(note)}</small></figcaption>
    <button data-photo aria-label="查看${escapeText(title)}原图"><img src="${path}" alt="${escapeText(title)}"></button></figure>`;
}
function summary(e){
  return `<section><strong>实际停止 · ${ends(e)}</strong><div>${escapeText(e.summary)}<br>
    <small>${escapeText(e.stop)}　·　执行轨迹　${moves(e)}</small></div></section>
    <div class="panel stats">${stat('正式动作',e.actions)}${stat('API 发送',e.api)}${stat('Token',e.tokens.toLocaleString('en-US'))}
    ${stat('实际渲染',e.renders)}${stat('运行耗时',e.seconds.toFixed(2)+' s')}${stat('最终像素分',e.frames.at(-1).score.toFixed(4))}</div>`;
}
function detail(e,i){
  const fs=e.frames,n=fs.length,f=fs[i],last=fs.at(-1),p=f.pose;
  const note = e.strategy==='Basic'?'LMH 构图依据':e.strategy==='Coach'?'Coach 摄影指导':'决策依据';
  const buttons=fs.map((t,j)=>`<button data-index="${j}" aria-pressed="${j===i}" title="${escapeText(t.action)}"><img src="${t.image}" alt="">${j?'第 '+j+' 轮':'起点'}</button>`).join('');
  const options=fs.map((_,j)=>`<option value="${j}" ${i===j?'selected':''}>${roundName(j,n)}</option>`).join('');
  page.innerHTML=`<div class="row"><h2>${escapeText(e.scene)}　·　${escapeText(e.strategy)}</h2>
    <span class="muted">${e.scene==='白陶静物'?'44 mm　/　Cycles　/　512 × 512':'37 mm　/　EEVEE　/　480 × 270'}　 ·　真实自主摄影记录</span></div>
    <div class="panel"><div class="photos ${e.scene==='白陶静物'?'square':''}">
    ${photo(fs[0].image,'初始图片','起点')}${photo(f.image,roundName(i,n),f.action,true)}${photo(e.target,'目标图片','固定参考')}</div>
    <div class="controls"><button id="prev" ${i?'':'disabled'}>‹ 上一轮</button>
    <select id="round" aria-label="选择轮次">${options}</select>
    <button id="next" ${i===n-1?'disabled':''}>下一轮 ›</button>
    <div class="strip">${buttons}</div>
    <button data-photo class="accent" title="查看实际最终图">最终图 ↗<img hidden alt="实际最终图" src="${last.image}"></button></div></div>
    <div class="duo"><article class="panel"><div class="row"><h3>本轮视觉判断</h3>${badge(f.view,f.view.includes('未')?'info':f.view.includes('不同')?'warn':'')}</div>
    <p>${escapeText(f.vision)}</p><div class="rule"></div><h3>${f.next?'下一步已执行　'+escapeText(f.next):'停止　'+ends(e)}</h3>
    <p class="muted">${f.next?note+' · ':''}${escapeText(f.why)}</p></article>
    <article class="panel"><div class="row"><h3>独立评估</h3>${badge(f.passed?'二维通过':'二维未过',f.passed?'':'warn')}</div>
    <p class="muted">中心 X / Y / 高度误差（百分点）</p>
    <h2>${err(f)}</h2><div class="rule"></div><div class="stats">
    ${stat('方位误差',az(f))}${stat('高度差',p?p.height.toFixed(3):'—')}${stat('半径差',p?p.radius.toFixed(3):'—')}${stat('像素分',f.score.toFixed(4))}</div>
    </article></div>${summary(e)}`;
  $('#prev').onclick=()=>route(e.id,i-1);
  $('#next').onclick=()=>route(e.id,i+1);
  $('#round').onchange=ev=>route(e.id,+ev.target.value);
  document.querySelectorAll('[data-index]').forEach(b=>b.onclick=()=>route(e.id,+b.dataset.index));
}
function compare(){
  page.innerHTML='<div class="row"><h2>Waterspeed A → B　·　三方对照</h2><small>同一场景与参考图　/　37 mm　/　真实最终机位</small></div>'+
  '<section>三组任务定义与输入不同，不能视为严格单变量消融。Basic只按二维构图控制，Coach按步骤规划与三图验收，Semantic-Lite结合场景朝向与最新双图逐轮决策。</section>'+
  '<div class="grid">'+ab.map(id=>{
    const e=records.find(r=>r.id===id), f=e.frames.at(-1);
    return `<article class="card"><div class="row"><h3>${e.strategy}</h3>${badge(ends(e),isBudget(e)?'warn':e.strategy==='Basic'?'info':'')}</div>
      ${photo(f.image,'实际最终图',moves(e),true)}
      <div class="pair">${photo(e.frames[0].image,'初始 A')}${photo(e.target,'目标 B')}</div>
      <div class="stats">${stat('方位误差',az(f))}${stat('像素分',f.score.toFixed(4))}${stat('API / Token',e.api+' / '+e.tokens)}</div>
      <p>二维${f.passed?'通过':'未过'}　X / Y / H　${err(f)}</p><div class="rule"></div>
      <p>${escapeText(e.summary)}</p><button class="bottom" data-open="${id}">查看逐轮记录 →</button></article>`;
  }).join('')+'</div><section>三组起始方位误差均为100.855°。Semantic-Lite最终仍有0.720的高度差和0.411的半径差。观察面匹配不等于完整机位复现。</section>';
  document.querySelectorAll('[data-open]').forEach(b=>b.onclick=()=>route(b.dataset.open));
}
function route(id,i){
  location.hash=id+(i==null?'':'/'+i);
}
// Private image overlays are optional. Keep the measured values visible without broken photos.
page.addEventListener('error',ev=>{
  const img=ev.target;
  if(img.tagName!=='IMG'||!img.isConnected)return;
  const button=img.closest('button');
  if(button.hasAttribute('data-photo'))button.disabled=true;
  const missing=document.createElement('span');
  missing.className='missing';
  missing.textContent=button.hasAttribute('data-index')?'无图':'图片未安装';
  img.replaceWith(missing);
  if(!$('#asset-note')){
    const note=document.createElement('section');
    note.id='asset-note';
    note.textContent='图片未加载。汽车图片需从团队授权包补入 history/images 后刷新。仍可查看逐轮决策和实测数据。';
    page.prepend(note);
  }
},true);
function render(){
  const [id,index]=location.hash.slice(1).split('/');
  const multi=id==='compare';
  const e=records.find(r=>r.id===id)||records.find(r=>r.id==='semantic-vase')||records[0];
  if(!multi) picker.value=e.id;
  $('label').hidden=multi;
  $('#single').setAttribute('aria-pressed',!multi);
  $('#compare').setAttribute('aria-pressed',multi);
  if(multi) compare();
  else detail(e,Number.isInteger(+index)&&index>=0&&index<e.frames.length?+index:e.frames.length-1);
}
records.forEach(e=>picker.add(new Option(e.strategy+'　·　'+e.scene,e.id)));
picker.onchange=()=>route(picker.value);
$('#single').onclick=()=>route(picker.value);
$('#compare').onclick=()=>route('compare');
page.onclick=ev=>{
  const b=ev.target.closest('[data-photo]');
  if(b){$('dialog img').src=b.querySelector('img').src;$('dialog').showModal();}
};
$('#close').onclick=()=>$('dialog').close();
window.onhashchange=render;
render();
