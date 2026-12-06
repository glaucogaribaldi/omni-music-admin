function getEndpointUrl(endpoint, params) {
  const ep = (endpoint.startsWith("/") ? endpoint : "/" + endpoint) + (params ? "?" + new URLSearchParams(params) : "");
  if (window.OMA_USE_PHP_PROXY || ["pianodivino.com", "www.pianodivino.com"].includes(location.hostname)) {
    return "proxy.php?__ep=" + encodeURIComponent(ep);
  }
  if (window.OMA_API_BASE) {
    return window.OMA_API_BASE + ep;
  }
  return "." + ep;
}


// Session & Authentication Helpers
let activeToken = window.OMA_ACTIVE_TOKEN || localStorage.getItem("oma_token") || "";
let currentUser = localStorage.getItem("oma_user") || "Guest";
let isGlobalAdmin = localStorage.getItem("oma_is_admin") === "true";

function updateAuthUI() {
  const label = $("userBadgeLabel");
  const role = $("userRoleBadge");
  if (label && role) {
    label.textContent = currentUser;
    role.textContent = isGlobalAdmin ? "Global Admin" : (currentUser === "Guest" ? "Guest" : "Client Operator");
    role.style.background = isGlobalAdmin ? "#e9a963" : (currentUser === "Guest" ? "#cbd4cc" : "#289e86");
    role.style.color = isGlobalAdmin ? "#111412" : (currentUser === "Guest" ? "#333" : "#fff");
  }
}

function openLoginModal() {
  const dlg = $("loginDialog");
  if (dlg) {
    $("loginUserId").value = currentUser !== "Guest" ? currentUser : "";
    $("loginPassword").value = "";
    $("loginOutput").textContent = "";
    dlg.showModal();
  }
}

function setQuickLogin(uid, pwd) {
  $("loginUserId").value = uid;
  $("loginPassword").value = pwd;
  $("loginOutput").textContent = "";
}

async function performLogin(userId, password) {
  const out = $("loginOutput");
  out.textContent = "Authenticating...";
  try {
    const loginUrl = getEndpointUrl("/api/auth/login");
    const res = await fetch(loginUrl, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({user_id: userId, password: password})
    });
    const data = await res.json();
    if (!res.ok) {
      out.textContent = data.error || "Authentication failed.";
      return;
    }
    activeToken = data.token;
    currentUser = data.user_id;
    isGlobalAdmin = data.is_global_admin;
    window.OMA_ACTIVE_TOKEN = activeToken;
    localStorage.setItem("oma_token", activeToken);
    localStorage.setItem("oma_user", currentUser);
    localStorage.setItem("oma_is_admin", String(isGlobalAdmin));
    updateAuthUI();
    $("loginDialog").close();
    // Refresh clients selector for authorized accessible clients
    const clientSel = $("client");
    clientSel.replaceChildren();
    if (isGlobalAdmin) {
      clientSel.add(new Option("All clients", "ALL"));
    }
    for (const c of (data.accessible_clients || [])) {
      clientSel.add(new Option(c, c));
    }
    editClient = data.accessible_clients && data.accessible_clients.length ? data.accessible_clients[0] : null;
    if (editClient) clientSel.value = editClient;
    try {
      if (area === 'Overview') {
        showOverview();
      } else {
        await load();
      }
    } catch (e) {
      console.warn('Post-login refresh error:', e);
    }
  } catch (err) {
    out.textContent = "Sign in network failure.";
  }
}

'use strict';
const $=id=>document.getElementById(id);
const esc=value=>String(value??'').replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const sample=location.protocol==='file:';
const sections={Overview:[],Catalog:['Products','Recordings'],Publishing:['Works'],Royalties:['Statements','Allocations','Split rules'],Operations:['Contracts','Live calendar','Approvals','Agent jobs','YouTube']};
const config={
 Products:['releases','uscita_id',[['Product','titolo'],['Product ID','uscita_id'],['Type','formato'],['Barcode','upc_ean'],['Release date','data_uscita'],['Tracks','num_tracce'],['Client','cliente_id'],['Delivery status','stato_ddex']]],
 Recordings:['recordings','registrazione_id',[['Recording','titolo'],['ISRC','isrc_normalized'],['Artist','artista_nome'],['Version','versione'],['Client','cliente_id'],['Products','num_uscite']]],
 Works:['works','opera_id',[['Work','titolo'],['Work ID','opera_id'],['ISWC','iswc_test'],['Society work code','codice_collecting_test'],['Recordings','num_incisioni'],['Client','cliente_id']]],
 Statements:['royalties','import_id',[['Statement','import_id'],['Period','periodo'],['Imported','created_at']]],
 Allocations:['royalties','riga_id',[['Source row','riga_id'],['Beneficiary','beneficiario'],['Recording','registrazione_id'],['Amount (EUR)','importo_spettante']]],
 'Split rules':['royalties','regola_id',[['Rule','regola_id'],['Catalog','catalogo_id'],['Recording override','registrazione_id'],['Beneficiary','beneficiario_test'],['Share (%)','quota_percento']]],
 Contracts:['governance','contratto_id',[['Contract','contratto_id'],['Client','cliente_id'],['Signature status','stato_firma'],['Version','versione'],['Expiry','scadenza']]],
 'Live calendar':['governance','evento_id',[['Event','evento_id'],['Artist','artista_nome'],['Venue','luogo_venue'],['Event date','data_evento'],['Fee (EUR)','cachet_eur'],['INPS clearance','stato_agibilita_inps']]],
 Approvals:['governance','approval_id',[['Approval','approval_id'],['Object','oggetto_id'],['Client','cliente_id'],['Status','stato'],['Updated','updated_at']]],
 'Agent jobs':['governance','task_id',[['Job','task_id'],['Worker','subagent_id'],['Reported status','stato'],['Updated','updated_at']]],
 YouTube:['','',[['Channel','channel'],['Account','account']]]
};
const dataKeys={Statements:'imports',Allocations:'allocations','Split rules':'split_rules',Contracts:'contracts','Live calendar':'booking_events',Approvals:'approvals','Agent jobs':'subagent_tasks'};
const fixture={Products:[],Recordings:[],Works:[]};
['After the Tide','Glass Harbour','Second Sun','Night Index','The Signal Room','Parallel Lines','Northbound','Between Stations'].forEach((title,i)=>{
 const n=String(i+1).padStart(3,'0'),client='C-00'+(i%2+1);
 fixture.Products.push({uscita_id:'REL-'+n,titolo:title,formato:i%3?'Single':'Album',upc_ean:'0084135000'+n,data_uscita:'2026-12-'+String(i+10),num_tracce:i%3?1:9,cliente_id:client,stato_ddex:i%2?'Draft':'Delivered'});
 fixture.Recordings.push({registrazione_id:'REC-'+n,titolo:title,isrc_normalized:'ZZTST2600'+n,artista_nome:i%2?'North Window':'Field Notes',versione:'Studio',cliente_id:client,num_uscite:1});
 fixture.Works.push({opera_id:'WRK-'+n,titolo:title,iswc_test:'',codice_collecting_test:'',num_incisioni:1,cliente_id:client});
});
if(sample){
 fixture.Products.forEach((r,i)=>{
   r.demo_cover=demoCover(r.titolo,i);
   r.sampleTracks=(r.formato==='Album'?fixture.Recordings.filter(t=>t.cliente_id===r.cliente_id):[fixture.Recordings[i]]).map((t,j)=>({...t,disco:1,posizione:j+1}));
   r.num_tracce=r.sampleTracks.length;
 });
 fixture.Recordings.forEach((r,i)=>{r.demo_cover=demoCover(r.titolo,i);r.num_uscite=fixture.Products.filter(p=>p.sampleTracks.some(t=>t.registrazione_id===r.registrazione_id)).length});
}
const tr={'Singolo':'Single','Consegnata (ERN 4.3)':'Delivered (ERN 4.3)','Compositore':'Composer','Beneficiario A':'Beneficiary A','Beneficiario B':'Beneficiary B'};
function value(row,key){const x=row[key];if(x==null||x==='')return '—';if(tr[x])return tr[x];if(['stato','stato_agibilita_inps','stato_firma'].includes(key)){if(/attesa|pronta per approv/i.test(x))return 'Awaiting approval';if(/complet/i.test(x))return 'Completed';if(/attivo/i.test(x))return 'Reported active';if(/firma/i.test(x))return 'Awaiting signature';if(/apert|lavoraz|verifica/i.test(x))return 'In progress';return 'Under review'}if(key==='stato_ddex'){if(/bozza/i.test(x))return 'Draft';if(/approv/i.test(x))return 'Awaiting approval';if(/consegn/i.test(x))return 'Delivered';if(!['Delivered','Draft'].includes(x))return 'Under review'}return String(x)}
let area='Catalog',tab='Products',offset=0,total=0,items=[],seq=0,editClient=null,columns={},timer;
const size=25;
function buttons(el,list,active,handler){el.replaceChildren();for(const name of list){const b=document.createElement('button');b.textContent=name;b.setAttribute('aria-current',String(name===active));b.onclick=()=>handler(name);el.append(b)}}
function navigate(a,t){area=a;tab=t;offset=0;$('overview').hidden=a!=='Overview';$('catalogPanel').hidden=a==='Overview';$('crumb').textContent=a.toUpperCase();$('description').textContent=({Overview:'Your catalog at a glance.',Catalog:'Manage your catalog and releases.',Publishing:'Explore your works and rights.',Royalties:'Review statements and allocations.',Operations:'Manage contracts, live events and approvals.'})[a];document.querySelectorAll('.productFilter').forEach(el=>el.hidden=t!=='Products');$('from').value=$('delivery').value='';$('heading').textContent=area;buttons($('nav'),Object.keys(sections),area,n=>navigate(n,sections[n][0]));if(a==='Overview'){showOverview();return}buttons($('tabs'),sections[area],tab,n=>navigate(area,n));$('search').value='';const options=t==='Works'?[['','All works'],['missing_iswc','Awaiting ISWC']]:t==='Recordings'?[['','All recordings'],['shared_master','Shared master'],['missing_iswc','Awaiting ISWC']]:t==='Products'?[['','All types'],['Album','Album'],['Single','Single'],['EP','EP']]:[];$('filterLabel').hidden=!options.length;$('filter').innerHTML=options.map(([v,l])=>'<option value="'+v+'">'+l+'</option>').join('');load()}
async function api(path,params){const url=getEndpointUrl('/api/'+path, params);const r=await fetch(url,{headers:{'Authorization':'Bearer '+(activeToken||window.OMA_ACTIVE_TOKEN||''),'X-OMA-Token':(activeToken||window.OMA_ACTIVE_TOKEN||''),'X-OMA-Client':$('client').value||'C-00001','X-OMA-User':'giacomo.admin@pianodivino.com'}});if(!r.ok)throw Error('Request failed');return r.json()}
function visible(){if(!tab||!config[tab])return [];return config[tab][2].filter(([,k])=>!(columns[tab]||[]).includes(k))}
async function load(){if(area==='Overview'){showOverview();return;}if(!tab||!config[tab])tab='Products';const ticket=++seq,p=config[tab],needle=$('search').value.trim(),client=$('client').value,filter=$('filter').value;
 items=[];total=0;$('rows').replaceChildren();$('status').textContent='Loading…';$('head').innerHTML='<tr>'+visible().map(([l])=>'<th scope="col">'+l+'</th>').join('')+'</tr>';
 try{let list=[],count=0;
 if(sample||dataKeys[tab]||tab==='YouTube'){let source=sample?(fixture[tab]||[]):tab==='YouTube'?[]:(await api(p[0],{cliente_id:client}))[dataKeys[tab]];source=source.filter(x=>(client==='ALL'||!x.cliente_id||x.cliente_id===client)&&Object.values(x).some(v=>String(v).toLowerCase().includes(needle.toLowerCase())));if(filter&&tab==='Products')source=source.filter(x=>value(x,'formato')===filter);if(filter==='missing_iswc'&&tab==='Works')source=source.filter(x=>!x.iswc_test);if(filter==='shared_master'&&sample)source=source.filter(x=>x.num_uscite>1);if(tab==='Products')source=source.filter(x=>(!$('delivery').value||value(x,'stato_ddex')===$('delivery').value)&&(!$('from').value||x.data_uscita>=$('from').value));count=source.length;list=source.slice(offset,offset+size)}
 else{const d=await api(p[0],{q:needle,cliente_id:client,filter,delivery:$('delivery').value,from:$('from').value,limit:size,offset});count=d.total;list=d.items}
 if(ticket!==seq)return;items=list;total=count;paint()
 }catch{if(ticket===seq){$('status').textContent='The catalog could not be loaded. Please try again.';$('prev').disabled=$('next').disabled=true}}}
function paint(){const cols=visible();$('head').innerHTML='<tr>'+cols.map(([l])=>'<th scope="col">'+l+'</th>').join('')+'</tr>';$('rows').innerHTML=items.map((r,i)=>'<tr>'+cols.map(([,key],j)=>'<td>'+(j===0?'<button class="link" data-i="'+i+'">'+(['Products','Recordings'].includes(tab)?catalogCover(r):'')+esc(value(r,key))+'</button>':key==='stato_ddex'?'<span class="pill">'+esc(value(r,key))+'</span>':esc(value(r,key)))+'</td>').join('')+'</tr>').join('');$('rows').querySelectorAll('button').forEach(b=>b.onclick=()=>details(items[Number(b.dataset.i)]));$('status').textContent=total?(offset+1)+'–'+Math.min(offset+size,total)+' of '+total.toLocaleString('en-US')+' results':tab==='YouTube'?'No connected YouTube account in this workspace.':'No matching records.';$('prev').disabled=offset===0;$('next').disabled=offset+size>=total}
function modal(title,html){$('dt').textContent=title;$('body').innerHTML=html;if(!$('detail').open)$('detail').showModal()}
function listing(name,rows,render){return '<section class="section"><h2>'+esc(name)+'</h2>'+(rows.length?'<ul class="list">'+rows.map(r=>'<li>'+render(r)+'</li>').join('')+'</ul>':'<p class="note">No records linked.</p>')+'</section>'}
function related(section,row,id,label){return '<button class="link" data-target="'+section+'" data-id="'+esc(row[id])+'">'+esc(row[label])+'</button>'}
function share(v){return v==null?'Unknown':(v/100).toFixed(2)+'% · '+String(v).padStart(5,'0')}
async function details(r){const selected=tab,[endpoint,key,cols]=config[tab];let media,tracklist;const summary=()=>'<p>'+cols.slice(1).map(([l,k])=>esc(l)+' <strong>'+esc(value(r,k))+'</strong>').join(' · ')+'</p>';let html=summary();try{
 if(['Products','Recordings','Works'].includes(selected)){let d=sample?{}:await api(endpoint+'/'+encodeURIComponent(r[key]),{cliente_id:$('client').value});if(selected==='Products'||selected==='Recordings'){
 const entity=selected==='Products'?'release':'recording';
 media=sample?(demoMedia.get(r[key])||{}):(d.assets||{});
 tracklist=selected==='Products'?(sample?r.sampleTracks:d.tracklist):[];
 if(selected==='Products')r.num_tracce=tracklist.length;
 html=assetPanel(entity,r,media)+summary();
 if(entity==='release'&&(sample||editClient===r.cliente_id))html+='<button id="editRelease">Edit release</button> <button id="ernTest">Prepare DDEX test package</button>';
 }
 if(selected==='Products')html+=listing('Tracklist',tracklist,x=>'Disc '+esc(x.disco)+' · '+esc(x.posizione)+' &nbsp; '+related('Recordings',x,'registrazione_id','titolo')+' · '+esc(x.isrc_normalized));if(selected==='Recordings'){html+=listing('Linked works',sample?fixture.Works.filter(x=>x.titolo===r.titolo):d.opere_interpretate,x=>related('Works',x,'opera_id','titolo')+' · '+esc(x.opera_id));html+=listing('Products',sample?fixture.Products.filter(x=>x.sampleTracks.some(t=>t.registrazione_id===r.registrazione_id)):d.presente_nelle_uscite,x=>related('Products',x,'uscita_id','titolo'));html+=listing('Neighbouring rights',d.diritti_connessi||[],x=>esc(x.rapporto_id)+' · '+esc(x.soggetto_nome))}
 if(selected==='Works'){const shares=sample?[{party_name:'Field Notes',role:'C',basis:'ownership',pr:5000,mr:1667,sr:null}]:d.quote_editoriali;html+=listing('Publishing interests',shares,x=>esc(x.party_name||x.party_id)+' · '+esc(x.role)+' · '+esc(x.basis)+' '+esc(x.territory||'')+'<br>PR '+share(x.pr)+' &nbsp; MR '+share(x.mr)+' &nbsp; SR '+share(x.sr));html+=listing('Linked recordings',sample?fixture.Recordings.filter(x=>x.titolo===r.titolo):d.incisioni_collegate,x=>related('Recordings',x,'registrazione_id','titolo')+' · '+esc(x.isrc_normalized));html+='<p>Client register · '+esc(d.replicas?.client||'Unconnected')+'<br>Master register · '+esc(d.replicas?.master||'Unconnected')+'</p>';if(editClient===r.cliente_id){modal(value(r,cols[0][1]),html+'<button id="editwork">Edit work</button>');$('editwork').onclick=()=>createWork(r,shares);return}}}
 modal(value(r,cols[0][1]),html);if(media)bindAssets(selected==='Products'?'release':'recording',r,media,tracklist)
 }catch{modal('Record unavailable','<p>Close this window and try again.</p>')}}
function createWork(existing=null, prior=[]){modal(existing?'Edit work':'New work','<form id="workForm"><label>Work title<input name="title" required maxlength="250"></label><label>ISWC (when assigned)<input name="iswc"></label><div id="interests"></div><button type="button" id="add">Add publishing interest</button><p class="note">Saving queues the client and master registers. Prepare a CWR file when creating a registration.</p><output></output><button class="primary">Save draft</button></form>');const f=$('workForm'),id=existing?.opera_id||crypto.randomUUID();f.elements.title.value=existing?.titolo||'';f.elements.iswc.value=existing?.iswc_test||'';$('add').onclick=()=>{const el=document.createElement('fieldset');el.className='section';el.innerHTML='<legend>Publishing interest</legend><div class="fields"><label>Party ID<input name="party" required></label><label>Role<select name="role"><option>C</option><option>A</option><option>CA</option><option>E</option><option>SE</option><option>AM</option></select></label><label>Share type<select name="basis"><option>ownership</option><option>collection</option></select></label><label>Territory code<input name="territory"></label></div><div class="fields">'+['PR','MR','SR'].map(k=>'<label>'+k+' share (%)<input type="number" step=".01" min="0" max="100" name="'+k+'"></label>').join('')+'</div><button type="button">Remove</button>';el.querySelector('button').onclick=()=>el.remove();$('interests').append(el)};for(const interest of prior){$('add').click();const field=$('interests').lastElementChild;for(const [key,val] of Object.entries({party:interest.party_id,role:interest.role,basis:interest.basis,territory:interest.territory,PR:interest.pr,MR:interest.mr,SR:interest.sr})){const input=field.querySelector('[name="'+key+'"]');if(key==='role'&&![...input.options].some(o=>o.value===val))input.add(new Option(val,val));input.value=['PR','MR','SR'].includes(key)?(val==null?'':(val/100).toFixed(2)):val||''}}f.onsubmit=async ev=>{ev.preventDefault();const interests=[...f.querySelectorAll('fieldset')].map(e=>{const val=n=>e.querySelector('[name="'+n+'"]').value;const cents=n=>val(n)===''?null:Math.round(Number(val(n))*100);return {party_id:val('party'),role:val('role'),basis:val('basis'),territory:val('territory'),pr:cents('PR'),mr:cents('MR'),sr:cents('SR')}});if(sample||!editClient){f.querySelector('output').textContent='Preview only. Open the local staging editor to save this draft.';return}try{const result=await fetch(getEndpointUrl('/api/works'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({work_id:id,title:f.elements.title.value,iswc:f.elements.iswc.value,expected_version:existing?.version||0,interests})});if(!result.ok)throw Error();$('detail').close();navigate('Publishing','Works');$('search').value=id;await load()}catch{f.querySelector('output').textContent='Could not save. Check the party IDs, rights and territory.'}}}
$('body').addEventListener('click',async e=>{const b=e.target.closest('button[data-target]');if(!b)return;const t=b.dataset.target,id=b.dataset.id;try{const d=sample?null:await api(config[t][0]+'/'+encodeURIComponent(id),{cliente_id:$('client').value});const row=sample?fixture[t].find(x=>x[config[t][1]]===id):d[{Products:'release',Works:'work',Recordings:'recording'}[t]];navigate(t==='Works'?'Publishing':'Catalog',t);await details(row)}catch{modal('Record unavailable','<p>Close this window and try again.</p>')}});
$('newRelease').onclick=()=>releaseEditor();
$('newRec').onclick=()=>{
 modal('New recording','<form id="recordForm"><label>Recording title<input name="title" required></label><div class="fields"><label>ISRC<input name="isrc" required></label><label>Duration (seconds)<input name="duration" type="number" step="1" min="1" required></label></div><div class="fields"><label>Catalog ID<input name="catalog_id" required></label><label>Artist ID<input name="artist_id" required></label></div><label>Publishing work<select name="choice"><option value="existing">Link existing work(s)</option><option value="new">Create a new draft work</option></select></label><label id="workIds">Work IDs in performance order, separated by commas<input name="ids" required></label><output></output><button class="primary">Save recording</button></form>');
 const f=$('recordForm'),recording_id=crypto.randomUUID();
 f.elements.choice.onchange=()=>{const existing=f.elements.choice.value==='existing';$('workIds').hidden=!existing;f.elements.ids.required=existing};
 f.onsubmit=async ev=>{ev.preventDefault();if(!editClient){f.querySelector('output').textContent='Open the local staging editor to save this recording.';return}
 const p=Object.fromEntries(new FormData(f));p.recording_id=recording_id;p.duration=Number(p.duration);p.work_ids=p.choice==='new'?[]:p.ids.split(',').map(s=>s.trim());
 try{const response=await fetch(getEndpointUrl('/api/recordings'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)});if(!response.ok)throw Error();$('detail').close();navigate('Catalog','Recordings');$('search').value=p.isrc.replaceAll('-','');await load();const saved=await api('recordings/'+recording_id,{cliente_id:editClient});await details(saved.recording)}catch{f.querySelector('output').textContent='Check the ISRC, catalog, artist and work IDs.'}}
};
$('new').onclick=()=>createWork();$('close').onclick=()=>$('detail').close();$('colbtn').onclick=()=>{modal('Visible columns','<div id="columns">'+config[tab][2].map(([l,k],i)=>'<label><input type="checkbox" data-k="'+k+'" '+(visible().some(x=>x[1]===k)?'checked ':'')+(!i?'disabled':'')+'>'+l+'</label>').join('')+'</div>');$('columns').onchange=()=>{columns[tab]=[...$('columns').querySelectorAll('input:not(:checked)')].map(n=>n.dataset.k);paint()}};
$('search').oninput=()=>{clearTimeout(timer);timer=setTimeout(()=>{offset=0;load()},180)};$('delivery').onchange=$('from').onchange=$('filter').onchange=$('client').onchange=()=>{offset=0;load()};$('prev').onclick=()=>{offset-=size;load()};$('next').onclick=()=>{offset+=size;load()};
(async()=>{try{const overview=sample?{clients:[{cliente_id:'C-001'},{cliente_id:'C-002'}]}:await api('overview');for(const c of overview.clients){$('client').add(new Option(c.cliente_id,c.cliente_id))}editClient=overview.edit_client||null;if(editClient)$('client').value=editClient;$('mode').textContent=sample?'Design preview':editClient?'Client workspace':'Read-only catalog'}catch{$('mode').textContent='Offline'}navigate('Overview',null);const id=new URLSearchParams(location.search).get('release');if(id&&!sample){try{const d=await api('releases/'+encodeURIComponent(id),{cliente_id:editClient||'ALL'});await details(d.release)}catch{modal('Release unavailable','<p>Open a release from the catalog.</p>')}}})();

$('viewCatalog').onclick=()=>navigate('Catalog','Products');
async function showOverview() {
  const box=$('metrics'), latest=$('latest');
  box.innerHTML='<p class="note">Loading your workspace…</p>';
  latest.innerHTML='';
  try {
    const overview=sample?{metrics:{total_recordings:fixture.Recordings.length,total_works:fixture.Works.length,total_releases:fixture.Products.length,pending_approvals:0}}:await api('overview',{cliente_id:$('client').value});
    const data=sample?{items:fixture.Products.slice(0,4)}:await api('releases',{cliente_id:$('client').value,limit:4});
    if(area!=='Overview')return;
    const metrics=[['Recordings','total_recordings'],['Works','total_works'],['Releases','total_releases'],['Pending approvals','pending_approvals']];
    box.innerHTML=metrics.map(([label,key])=>'<div class="metric"><span>'+label+'</span><strong>'+esc(Number(overview.metrics[key]||0).toLocaleString('en-US'))+'</strong></div>').join('');
    for(const release of data.items){
      const card=document.createElement('button');card.className='release-card';
      const url=coverUrl(release);
      card.innerHTML=(url?'<img alt="" src="'+esc(url)+'">':'<span class="release-placeholder">♫</span>')+'<strong>'+esc(value(release,'titolo'))+'</strong><span>'+esc(value(release,'formato'))+' · '+esc(value(release,'data_uscita'))+'</span>';
      card.onclick=()=>{navigate('Catalog','Products');details(release)};
      latest.append(card);
    }
    if(!data.items.length)latest.textContent='No releases found.';
  }catch{box.innerHTML='<p class="note">Sign in to view your workspace.</p>';latest.textContent=''}
}


window.addEventListener("DOMContentLoaded", () => {
  updateAuthUI();
  const form = $("loginForm");
  if (form) {
    form.onsubmit = (e) => {
      e.preventDefault();
      performLogin($("loginUserId").value.trim(), $("loginPassword").value);
    };
  }
});
