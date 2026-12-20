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
let movieTimer;
function moviePlayer(src){
  return `<video controls preload="metadata" src="${src}"></video><a download href="${src}">下载 MP4 ↓</a>`;
}
async function installMovie(e){
  const box=$('#movie');
  const msg=box.querySelector('p'), button=box.querySelector('button'), player=box.querySelector('.player');
  button.onclick=()=>{button.disabled=true;check(true);};
  if(e.id==='semantic-ab'){
    player.innerHTML=moviePlayer('media/Waterspeed-AB-orbit.mp4');
    player.querySelector('video').onerror=()=>{player.innerHTML='';msg.textContent='视频文件未安装。';check();};
    return;
  }
  async function check(start=false){
    if(!box.isConnected)return;
    if(!/^https?:$/.test(location.protocol)){
      button.hidden=false;button.disabled=true;msg.textContent='本页为离线文件。使用「启动摄影.cmd → 历史实验展示」可检查本机生成条件。';return;
    }
    try{
      const r=await fetch('/video/'+encodeURIComponent(e.id),start?{method:'POST',headers:{'X-Photo-Movie':'generate'}}:{});
      const data=await r.json();
      if(!box.isConnected)return;
      msg.textContent=data.note;button.hidden=false;button.disabled=!data.enabled;
      if(data.file){player.innerHTML=moviePlayer(data.file);button.hidden=true;}
      if(data.busy)movieTimer=setTimeout(check,1500);
    }catch{msg.textContent='未连接本机视频生成服务，仍可浏览摄影结果。';button.hidden=false;button.disabled=true;}
  }
  check();
}
function detail(e,i){
  clearTimeout(movieTimer);
  const fs=e.frames,n=fs.length,f=fs[i],p=f.pose;
  const options=fs.map((_,j)=>`<option value="${j}" ${i===j?'selected':''}>${roundName(j,n)}</option>`).join('');
  const sequence=fs.flatMap((frame,j)=>frame.guidance.map(g=>`<li><small>第 ${j} 轮</small> ${escapeText(g)}</li>`)).join('');
  const timeline=fs.map((t,j)=>`<figure><button data-photo><img src="${t.image}" alt="${roundName(j,n)}"></button><figcaption><button data-index="${j}" aria-pressed="${i===j}">${roundName(j,n)}</button><span>${t.guidance.map(escapeText).join('<br>')||'初始机位'}</span></figcaption></figure>`).join('');
  page.innerHTML=`<div class="row"><h2>${escapeText(e.scene)}　·　${escapeText(e.strategy)}</h2>${badge(e.outcome,isBudget(e)?'warn':'')}</div>
    <div class="controls"><button id="prev" ${i?'':'disabled'}>‹ 上一轮</button><select id="round" aria-label="选择轮次">${options}</select><button id="next" ${i===n-1?'disabled':''}>下一轮 ›</button></div>
    <div class="panel photos">${photo(fs[0].image,'初始照片')}${photo(f.image,i===n-1?'实际最终照片':'当前照片',roundName(i,n),true)}${photo(e.target,'目标照片')}</div>
    <article class="panel"><h3>实际完成的摄影动作</h3><ol class="guide">${sequence}</ol><p>${escapeText(e.summary)}</p></article>
    <article class="panel" id="movie"><h3>运镜视频</h3><small>根据真实动作轨迹连续重建</small><div class="player"></div><p></p><button hidden>生成运镜视频</button></article>
    <article class="panel"><h3>逐轮摄影照片</h3><div class="timeline">${timeline}</div></article>
    <details class="panel"><summary>技术详情 · 模型判断、独立误差与成本</summary>
    <h3>${roundName(i,n)}　${escapeText(f.view)}</h3><p>${escapeText(f.vision)}</p><p>${escapeText(f.why)}</p>
    <p>中心 X / Y / 高度误差（百分点）　${err(f)}　·　方位误差 ${az(f)}　·　高度差 ${p?p.height.toFixed(3):'—'}　·　半径差 ${p?p.radius.toFixed(3):'—'}　·　像素分 ${f.score.toFixed(4)}</p>${summary(e)}</details>`;
  $('#prev').onclick=()=>route(e.id,i-1);
  $('#next').onclick=()=>route(e.id,i+1);
  $('#round').onchange=ev=>route(e.id,+ev.target.value);
  document.querySelectorAll('[data-index]').forEach(b=>b.onclick=()=>route(e.id,+b.dataset.index));
  installMovie(e);
}


function compare(){
  page.innerHTML='<div class="row"><h2>Waterspeed A → B　·　三方对照</h2><small>同一场景与参考图　/　37 mm　/　真实最终机位</small></div>'+
  '<section>三组任务定义与输入不同，不能视为严格单变量消融。Basic只按二维构图控制，Coach按步骤规划与三图验收，Semantic-Lite结合场景朝向与最新双图逐轮决策。</section>'+
  '<div class="grid">'+ab.map(id=>{
    const e=records.find(r=>r.id===id), f=e.frames.at(-1);
    return `<article class="card"><div class="row"><h3>${e.strategy}</h3>${badge(ends(e),isBudget(e)?'warn':e.strategy==='Basic'?'info':'')}</div>
      ${photo(f.image,'实际最终图','',true)}
      <div class="pair">${photo(e.frames[0].image,'初始 A')}${photo(e.target,'目标 B')}</div>
      <p>${e.frames.flatMap(t=>t.guidance).map(escapeText).join('<br>')}</p><details><summary>独立误差与成本</summary><div class="stats">${stat('方位误差',az(f))}${stat('像素分',f.score.toFixed(4))}${stat('API / Token',e.api+' / '+e.tokens)}</div>
      <p>二维${f.passed?'通过':'未过'}　X / Y / H　${err(f)}</p></details><div class="rule"></div>
      <p>${escapeText(e.summary)}</p><button class="bottom" data-open="${id}">查看逐轮记录 →</button></article>`;
  }).join('')+'</div><section>三组起始方位误差均为100.855°。Semantic-Lite最终仍有0.720的高度差和0.411的半径差。观察面匹配不等于完整机位复现。</section>';
  document.querySelectorAll('[data-open]').forEach(b=>b.onclick=()=>route(b.dataset.open));
}
function route(id,i){
  location.hash=id+(i==null?'':'/'+i);
}
// Guard against an incomplete download. Keep the measured values visible without broken photos.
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
    note.textContent='图片未加载。请补齐项目中的 history/images 后刷新。仍可查看逐轮决策和实测数据。';
    page.prepend(note);
  }
},true);
function render(){
  const [id,index]=location.hash.slice(1).split('/');
  const multi=id==='compare';
  const e=records.find(r=>r.id===id)||records.find(r=>r.id==='semantic-ab')||records[0];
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
