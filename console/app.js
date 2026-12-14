const $=s=>document.querySelector(s),esc=s=>String(s??'').replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';')
const icons={
 plus:'M12 5v14M5 12h14',menu:'M3 6h18M3 12h18M3 18h18',close:'M6 6l12 12M6 18L18 6',
 layers:'M3 7l9-5 9 5-9 5zM3 12l9 5 9-5M3 17l9 5 9-5',
 cpu:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3',
 plug:'M12 6l6 6M14 8l5-5m-3 7 5-5M6 12l6 6M7 13l-3 3a3 3 0 0 0 4 4l3-3M9 15l3-3M17 7l-4-4m4 4 4 4',
 search:'M18 10a8 8 0 1 0-16 0 8 8 0 0 0 16 0M16 16l6 6',
 verified:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M7.5 12l3 3 6-6',
 warn:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 7v6m0 4h.01',
 running:'M2 12h5l3-8 4 16 3-8h5',chev:'M9 6l6 6-6 6',arrow:'M6 18 18 6M7 6h11v11',
 clock:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 6v6l4 2',
 repo:'M5 19V5a2 2 0 0 1 2-2h12v18H7a2 2 0 1 1 0-4h12M9 7h5',
 git:'M8 12H2m20 0h-6M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0',
 calendar:'M4 5h16v16H4zM8 3v4m8-4v4M4 10h16',
 retry:'M3 4v6h6M3 10a9 9 0 1 1 2 8',download:'M12 3v12m-5-5 5 5 5-5M4 16v5h16v-5',
 tokens:'M12 2L3 7v10l9 5 9-5V7zM3 7l9 5 9-5m-9 5v10',
 context:'M4 20a10 10 0 1 1 16 0H4zM12 15l5-7M6 14H5m14 0h-1M12 5v1',
 tool:'M14 6a5 5 0 0 0-5 7l-6 6 2 2 6-6a5 5 0 0 0 7-6l-3 3-3-3 3-3z',
 diff:'M5 3h10l4 4v14H5zM9 10h6m-3-3v6m-3 4h6',
 shield:'M12 2L4 5v7q0 6 8 10 8-4 8-10V5zM8 12l3 3 5-6',
 terminal:'M4 5l7 7-7 7M13 19h7',copy:'M9 9h12v12H9zM5 15H3V3h12v2',
 play:'M6 4v16l14-8z',stop:'M5 5h14v14H5z',file:'M8 6l-6 6 6 6m8-12 6 6-6 6M14 3l-4 18',
 task:'M5 4h14v16H5zM9 8h6m-6 4h6m-6 4h3',expand:'M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6'
}
const icon=(n,cl='')=>'<svg aria-hidden="true" class="ico '+cl+'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="'+icons[n]+'"/></svg>'
document.querySelectorAll('[data-icon]').forEach(e=>e.outerHTML=icon(e.dataset.icon))
const anti='<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><path fill="#66a9ff" d="M1 19Q5 18 8 7Q10 1 13 4L11 12Q8 21 1 19"/><path fill="#f6cf50" d="M10 4Q14 1 16 7L18 12L14 13Z"/><path fill="#ef7774" d="M14 13l4-1q2 6 5 7-6 2-9-6"/><path fill="#62dfaf" d="M8 14q4-6 8 0l-4-2z"/></svg>'
const py='<svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true"><path fill="#6ba5da" d="M6 7V5Q6 1 12 1t6 4v5q0 2-3 2H8q-3 0-3 5H3Q0 17 0 12t4-5h9V6H6z"/><path fill="#f8d269" d="M18 17v2q0 4-6 4t-6-4v-4q0-2 3-2h7q3 0 3-6h2q3 0 3 5t-4 5h-9v1h7z"/><circle cx="9" cy="4" r="1" fill="#111"/><circle cx="15" cy="20" r="1" fill="#111"/></svg>'
const btn=(a,n,t,cl='')=>'<button data-action="'+a+'" class="'+cl+'">'+icon(n)+t+'</button>'
const tone=s=>s==='verified'?'good':s==='running'?'purple':s==='stalled'||s==='unverified'?'warn':'bad'
const status=s=>icon(s==='verified'||s==='running'?s:'warn',tone(s))
const label=s=>{const t=String(s||'');return t?esc(t[0].toUpperCase()+t.slice(1).replaceAll('_',' ')):''}
const num=x=>Number(x).toLocaleString('en-US')
const when=t=>new Date(t*1000).toLocaleString('en-US',{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})
let state,run,view='runs',tab='Changes',selected,toastTimer,patches=[],loading=false
function toast(s){$('#toast').textContent=s;$('#toast').style.display='block';clearTimeout(toastTimer);toastTimer=setTimeout(()=>$('#toast').style.display='none',3500)}
async function api(url,body){
 const res=await fetch('/api/'+url,body?{method:'POST',headers:{'X-Monolith':state.csrf,'Content-Type':'application/json'},body:JSON.stringify(body)}:{})
 const data=await res.json();if(!res.ok)throw Error(data.error||'Request failed');return data
}
function historyList(){
 const term=$('#search').value.toLowerCase()
 $('#history').innerHTML=state.runs.filter(r=>(r.title+' '+r.repo).toLowerCase().includes(term)).map(r=>'<button class="entry '+(selected===r.id&&view==='runs'?'selected':'')+'" data-id="'+esc(r.id)+'" title="'+esc(r.title)+'">'+status(r.status)+'<strong>'+esc(r.title)+'</strong><small><span>'+esc(r.repo)+'</span>'+esc(when(r.started).split(',')[0])+'</small></button>').join('')||'<p class="pad">No runs found</p>'
}
function side(){
 historyList()
 document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.action===view))
 $('#connection').innerHTML=anti+'Antigravity <span class="dot '+(state.configured&&state.bridge?.client==='antigravity-client'?'good':'warn')+'"></span>'
 $('#connection').title=state.configured&&state.bridge?.client==='antigravity-client'?'Antigravity initialized':'View integration'
 $('#connection').setAttribute('aria-label',$('#connection').title)
 $('#hardware').innerHTML='<div class="row"><span><i class="dot good"></i>Local runtime</span>'+icon('cpu','purple')+'</div>'+state.gpus.map(([id,name,used,total])=>'<div class="gpu">GPU '+esc(id)+'<meter max="'+Number(total)+'" value="'+Number(used)+'"></meter>'+(Number(used)/1024).toFixed(1)+' GB</div>').join('')+(!state.gpus.length?'<p>GPU telemetry unavailable</p>':'')+(state.campaigns||[]).map(c=>'<div class="gpu" title="'+esc(c.current?'Attempt '+c.current.order+' · '+c.current.pair+' · '+c.current.arm+' · '+c.current.shape:'')+'">'+esc(c.name)+'<meter max="'+Number(c.total)+'" value="'+Number(c.done)+'"></meter>'+Number(c.done)+' / '+Number(c.total)+(c.paused?' · paused':!c.found?' · not started':c.done>=c.total?' · done':c.current?' · #'+Number(c.current.order)+' '+esc(c.current.arm):'')+'</div>').join('')
 $('#notice').textContent=state.draft?'1':''
 $('#draft').innerHTML=state.draft?anti+' Antigravity draft ready'+btn('draft','task','Review')+btn('dismiss','close','Dismiss','icon'):''
}
const kwSet=new Set(['def','if','elif','else','return','fn','let','pub','use','import','from','None','in','for','int','str','float','bool','mut'])
function syntax(line){
 return line.split(/(#[^\n]*|"[^"]*"|'[^']*'|\b(?:def|if|elif|else|return|fn|let|pub|use|import|from|None|in|for|int|str|float|bool|mut)\b|\b\d+(?:e\d+)?\b|\b\w+(?=\())/g).map((s,i)=>i%2?'<span class="'+(s.startsWith('#')?'comment':/^["']/.test(s)?'str':/^\d/.test(s)?'num':kwSet.has(s)?'kw':'fn')+'">'+esc(s)+'</span>':esc(s)).join('')
}
function diff(){
 patches=run.patch.split(/(?=^diff --git )/m).filter(Boolean)
 return patches.map((patch,id)=>{
 let a=0,b=0
 const file=patch.match(/^\+\+\+ b\/(.+)$/m)?.[1]||patch.match(/^--- a\/(.+)$/m)?.[1]||'Patch'
 let add=0,del=0,started=false
 const lines=patch.trimEnd().split('\n').map(l=>{
  if(l.startsWith('@@')){
   const m=l.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)/);if(!m)return ''
   started=true;a=+m[1];b=+m[2];return '<div class="hunk">'+esc(l)+'</div>'
  }
  if(!started)return ''
  const c=l[0],type=c==='+'?'add':c==='-'?'del':''
  if(type==='add')add++;if(type==='del')del++
  if(c==='\\')return '<div class="hunk">'+esc(l)+'</div>'
  return '<div class="loc '+type+'"><i>'+(c==='+'?'':a++)+'</i><i>'+(c==='-'?'':b++)+'</i><em>'+esc(c)+'</em><b>'+(type?esc(l.slice(1)):syntax(l.slice(1)))+'</b></div>'
 }).join('')
 return '<article class="panel"><div class="row panelhead"><div class="line">'+(file.endsWith('.py')?py:icon('file','purple'))+'<code>'+esc(file)+'</code></div><div class="line"><span class="delta good">+'+add+'</span><span class="delta bad">−'+del+'</span><button class="icon" title="Copy file diff" aria-label="Copy file diff" data-copy="'+id+'">'+icon('copy')+'</button></div></div><div class="diff"><div class="code">'+lines+'</div></div></article>'
 }).join('')||'<div class="panel empty"><h2>No patch exported</h2><p>'+esc(run.reason||'Waiting for a confirmed change.')+'</p>'+btn('Activity','running','View activity')+'</div>'
}
function activity(){
 let tools={}
 return '<div class="panel">'+run.events.map(e=>{
  let title='',note='',sym='running'
  if(e.kind==='intent'){tools[e.call_id]=e.tool;return ''}
  if(e.kind==='begin'){title='Workspace initialized';sym='repo'}
  if(e.kind==='request'){title='Model request '+e.request;note=num(e.input_tokens)+' input tokens'}
  if(e.kind==='outcome'){title=tools[e.call_id]||'Tool';sym='terminal';note=e.error_code||e.status}
  if(e.kind==='checkpoint_change'){title='Checkpoint saved';sym='git';note=e.tree.slice(0,9)}
  if(e.kind==='rejected'){title='Call rejected';sym='warn';note=e.code}
  if(e.kind==='early_check'){title='Safe-stop verification';sym='shield'}
  if(e.kind==='terminal'){title=label(e.status);sym=e.status==='verified'?'verified':'warn'}
  return title?'<div class="event">'+icon(sym,sym==='verified'?'good':sym==='warn'?'warn':'purple')+'<time>'+Number(e.elapsed_s).toFixed(2)+'s</time>'+esc(title)+'<small>'+esc(note)+'</small></div>':''
 }).join('')+(!run.events.length?'<div class="pad">Preparing model and sandbox…</div>':'')+'</div>'
}
const card=(title,content)=>'<article class="panel pad"><strong>'+title+'</strong>'+content+'</article>'
const fact=(key,val)=>'<div class="event"><span class="minor">'+key+'</span><small class="break">'+esc(val)+'</small></div>'
function renderTab(){
 const v=run.verification
 $('#body').innerHTML=tab==='Changes'?diff():tab==='Activity'?activity():tab==='Task'?card('Task','<p>'+esc(run.task)+'</p>')+card('Agent response','<p>'+esc(run.answer||run.reason||'Pending')+'</p>'):card('Independent verification','<p>'+esc(v?.reason||run.reason||'Pending')+'</p><pre>'+esc(run.check||v?.command?.join(' ')||'No command supplied')+'</pre><pre>'+esc([v?.stdout,v?.stderr].filter(Boolean).join('\n'))+'</pre>')+'<div class="panel">'+fact('Exit code',v?.exit_code??'—')+fact('Early check',run.early?'Yes':'No')+fact('Sandbox teardown',run.teardown?'Confirmed':'Unconfirmed')+fact('Patch SHA-256',run.digest||'—')+'</div>'
 document.querySelectorAll('.tab').forEach(b=>b.classList.toggle('on',b.dataset.action===tab))
}
function chart(values){
 if(values.length<2)return ''
 const max=Math.max(...values,1)
 return '<svg class="spark" viewBox="0 0 80 28" preserveAspectRatio="none">'+values.slice(-16).map((x,i,a)=>'<rect x="'+(i*80/a.length)+'" width="'+(64/a.length)+'" y="'+(28-27*x/max)+'" height="'+27*x/max+'" rx="2" fill="#a58bff" opacity="'+(.28+.65*i/a.length)+'"/>').join('')+'</svg>'
}
const metric=(n,t,v,s='',extra='')=>'<div class="metric"><div class="line">'+icon(n)+t+'</div><div class="value">'+v+' <small>'+s+'</small></div>'+extra+'</div>'
function render(){
 side()
 $('#crumbs').innerHTML=view==='runs'?'Runs '+icon('chev')+'<b>'+esc(run?.repo||'Workspace')+'</b>':label(view)
 const page=$('#page')
 if(view==='runtime'){
  const rt=state.runtime
  page.innerHTML='<h1>Runtime</h1><div class="stack panel">'+fact('Model',state.model)+fact('Backend',rt.endpoint?'Warm HTTP · '+rt.endpoint:'Routes · '+(rt.routes||'./routes'))+fact('Devices',rt.endpoint?'Server managed':'GPU '+(rt.gpus||'automatic')+' · '+rt.threads+' CPU threads')+fact('Context',num(rt.ctx)+' tokens · 1 slot')+fact('Budget',rt.max_requests+' requests · '+num(rt.timeout)+' s · '+num(rt.max_tokens)+' tokens per reply')+fact('Verification','verify_on_stop · rootless Podman')+fact('Slot',state.active?'Busy':'Idle')+'</div>'+state.gpus.map(([id,name,used,total,util])=>card('GPU '+esc(id)+' · '+esc(name),'<p>'+num(used)+' / '+num(total)+' MiB memory · '+esc(util)+'% utilization</p>')).join('')+card('Registered repositories','<p>'+esc(state.repos.join('\n'))+'</p>');return
 }
 if(view==='integrations'){
  page.innerHTML='<h1>Integrations</h1><div class="panel stack"><div class="pad"><h2 class="line">'+anti+' Antigravity</h2><p>Use monolith_draft in Antigravity to prepare a task here. Review the repository, files and check locally. Only you can start a run.</p></div>'+fact('Local MCP bridge',state.configured?'Configured':'Not configured')+fact('Last initialization',state.bridge?state.bridge.client+' · '+when(state.bridge.at):'Waiting for a client')+fact('Tools','monolith_draft · monolith_status')+'</div>'+card('Try in Antigravity','<p>Use monolith_draft to prepare a task to fix the pagination bug. Do not include secrets.</p><p>Restart Antigravity if you do not see the tools. The bridge returns the latest console status only. Patch text and logs stay here.</p>');return
 }
 if(!run){page.innerHTML='<div class="empty"><h2>No runs yet</h2>'+btn('new','plus','New run','primary')+'</div>';return}
 const busy=run.status==='running',peak=Math.max(...run.context,0),changes=(run.patch.match(/^diff --git /gm)||[]).length
 page.innerHTML='<div class="top"><div><div class="line"><h1>'+esc(run.title)+'</h1><span class="pill '+tone(run.status)+'">'+status(run.status)+label(run.status)+'</span></div><div class="meta"><span>'+icon('repo')+esc(run.repo)+'</span><span>'+icon('git')+'<code>'+esc(run.commit.slice(0,8))+'</code></span><span>'+icon('calendar')+esc(when(run.started))+'</span></div></div><div class="actions">'+(busy?btn('stop','stop','Stop run','bad'):(state.repos.includes(run.repo)?btn('rerun','retry','Re-run'):'')+(run.apply_command?btn('apply','copy','Copy apply command'):'')+(run.patch?btn('download','download','Download patch','primary'):''))+'</div></div><div class="stats">'+metric('clock','Duration',run.elapsed.toFixed(2),'s')+metric('running','Requests',run.requests,'/ '+Number(run.max_requests))+metric('tokens','Generated',busy?'—':num(run.generated),'tokens')+metric('context','Peak context',peak?(peak/run.ctx*100).toFixed(1)+'%':'—','',chart(run.context))+'</div><div class="tabs">'+['Changes','Activity','Verification','Task'].map((t,i)=>btn(t,['diff','running','shield','task'][i],t+(i===0?' <span class="count">'+changes+'</span>':''),'tab')).join('')+'</div><div id="body"></div>'
 renderTab()
}
async function refresh(force=false){
 if(loading&&!force)return
 loading=true
 try{
  state=await api('state')
  if(!selected)selected=state.runs[0]?.id
  if(selected&&(force||run?.status==='running'||run?.id!==selected)){
   const data=await api('runs/'+selected)
   if(data.id!==selected)return
   run=data
   if(!force&&run.status==='verified'&&tab==='Activity')tab='Changes'
   if(force)tab=run.status==='running'||!run.patch?'Activity':'Changes'
   render()
  }else if(force||view!=='runs')render()
  else side()
 }catch(e){toast('Runtime unavailable · '+e.message)}
 finally{loading=false;schedulePoll()}
}
const dialog=$('dialog'),form=$('form'),field=k=>form.elements.namedItem(k)
const budgetKeys=['max_requests','timeout','ctx','max_tokens','threads']
let available=new Set(),pickerVersion=0
async function loadFiles(){
 const version=++pickerVersion,repo=field('repo').value
 available.clear();$('#pick').value='';$('#tracked').replaceChildren()
 $('#paths').textContent=repo?'Loading…':'Select a repository'
 if(!repo)return
 try{
  const {files}=await api('repos/'+encodeURIComponent(repo)+'/files')
  if(version!==pickerVersion)return
  available=new Set(files)
  $('#paths').textContent=num(files.length)+' paths'
  suggest()
 }catch(err){if(version===pickerVersion)$('#paths').textContent='Type paths below'}
}
function suggest(){
 const term=$('#pick').value.toLowerCase(),options=[]
 for(const path of available){
  if(path.toLowerCase().includes(term))options.push(new Option(path,path))
  if(options.length===100)break
 }
 $('#tracked').replaceChildren(...options)
}
function addPath(role){
 const path=$('#pick').value
 if(!available.has(path)){$('#error').textContent='Select a tracked file first.';return}
 for(const name of ['files','readonly','create']){
  const paths=field(name).value.split('\n').map(s=>s.trim()).filter(s=>s&&s!==path)
  if(name===role)paths.push(path)
  field(name).value=paths.join('\n')
 }
 if(role==='readonly')$('details').open=true
 $('#error').textContent='';$('#pick').value='';suggest();$('#pick').focus()
}
field('repo').onchange=loadFiles
$('#pick').oninput=suggest
$('#pick').onkeydown=e=>{if(e.key==='Enter')e.preventDefault()}
function compose(mode){
 form.reset();$('#error').textContent=''
 field('repo').innerHTML=state.repos.map(n=>'<option>'+esc(n)+'</option>').join('')
 if(run&&state.repos.includes(run.repo))field('repo').value=run.repo
 if(mode==='rerun'){
  field('task').value=run.task;field('files').value=run.files.join('\n');field('create').value=run.create.join('\n');field('readonly').value=run.readonly.join('\n');field('check').value=run.check
 }
 form.dataset.draft=mode==='draft'?state.draft.id:''
 if(mode==='draft')field('task').value=state.draft.task
 $('details').open=Boolean(field('readonly').value||field('create').value)
 $('#options').open=false
 for(const k of budgetKeys){
  field(k).placeholder=state.defaults[k]
  if(mode==='rerun'&&run.runtime?.[k]!=null)field(k).value=run.runtime[k]
 }
 field('threads').disabled=Boolean(state.defaults.endpoint)
 field('threads').parentElement.hidden=field('threads').disabled
 loadFiles()
 dialog.showModal();dialog.scrollTop=0;field('task').focus({preventScroll:true})
}
form.onsubmit=async e=>{
 e.preventDefault()
 const data=Object.fromEntries(new FormData(form))
 data.share_check=field('share_check').checked
 for(const key of budgetKeys){if(data[key])data[key]=Number(data[key]);else delete data[key]}
 for(const k of ['readonly','create','files'])data[k]=data[k].split('\n').map(s=>s.trim()).filter(Boolean)
 const submit=$('[type=submit]');submit.disabled=true
 try{
  const r=await api('start',data);selected=r.id;view='runs';dialog.close()
  if(form.dataset.draft)await api('dismiss',{id:form.dataset.draft})
  await refresh(true)
 }catch(err){$('#error').textContent=err.message}finally{submit.disabled=false}
}
document.onclick=async e=>{
 const el=e.target.closest('[data-action],[data-id],[data-copy]');if(!el||!state)return
 const a=el.dataset.action
 try{
 if(a==='menu'){document.body.classList.toggle('open');return}
 if(a==='search'){const s=$('#search');s.hidden=!s.hidden;s.value='';historyList();s.focus();return}
 document.body.classList.remove('open')
 if(el.dataset.id){selected=el.dataset.id;view='runs';await refresh(true)}
 else if(['runs','runtime','integrations'].includes(a)){view=a;render()}
 else if(['Changes','Activity','Verification','Task'].includes(a)){tab=a;renderTab()}
 else if(['new','rerun','draft'].includes(a))compose(a)
 else if(a==='close')dialog.close()
 else if(a==='stop'&&confirm('Interrupt this run?'))await api('stop',{id:run.id})
 else if(a==='dismiss'){await api('dismiss',{id:state.draft.id});await refresh()}
 else if(a==='editable'||a==='readonly')addPath(a==='editable'?'files':'readonly')
 else if(a==='apply'){await navigator.clipboard.writeText(run.apply_command);toast('Dry-run command copied')}
 else if(a==='download'){
  const link=document.createElement('a');link.download='monolith-'+run.id+'.patch';link.href=URL.createObjectURL(new Blob([run.patch]));link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000)
 }else if(el.dataset.copy!==undefined){await navigator.clipboard.writeText(patches[el.dataset.copy]);toast('File diff copied')}
 }catch(err){toast(err.message)}
}
$('#search').oninput=historyList
document.onkeydown=e=>{if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'&&state&&!dialog.open){e.preventDefault();compose('new')}}
let pollTimer
function schedulePoll(){
 clearTimeout(pollTimer)
 if(!document.hidden)pollTimer=setTimeout(()=>{if(!document.hidden)refresh()},state?.active?3000:15000)
}
document.addEventListener('visibilitychange',()=>{
 clearTimeout(pollTimer)
 if(!document.hidden)refresh(!state)
})
if(!document.hidden)refresh(true)
