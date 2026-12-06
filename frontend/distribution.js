const demoMedia = new Map();

function demoCover(title, index) {
  const palette = [['#172b32','#e9a963'],['#513642','#edcaad'],['#234442','#d0df70'],['#38314c','#d7b8fd']];
  const [ink, paper] = palette[index % palette.length];
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 320;
  const g = canvas.getContext('2d');
  g.fillStyle = ink;
  g.fillRect(0,0,320,320);
  g.strokeStyle = paper;
  g.lineWidth = 4;
  for (let n=0; n<17; n++) {
    g.beginPath();
    g.ellipse(70+n*9,134+n,100-n*3,87,0.2*index+n*.035,0,Math.PI*2);
    g.stroke();
  }
  g.fillStyle = paper;
  g.font = 'bold 25px sans-serif';
  g.fillText(title.toUpperCase(),14,279,294);
  g.font = '12px monospace';
  g.fillText('OMA  /  STUDIO SERIES',15,302);
  return canvas.toDataURL('image/jpeg',.9);
}

function coverUrl(row) {
  if (row.demo_cover) return row.demo_cover;
  if (row.artwork_id) return 'api/artwork/'+encodeURIComponent(row.artwork_id);
  return '';
}

function catalogCover(row) {
  const url=coverUrl(row);
  return url ? '<img class="catalog-cover" alt="" src="'+esc(url)+'">' :
    '<span class="no-cover" aria-label="No artwork">♪</span>';
}

function assetPanel(entity, row, assets) {
  const art=assets.artwork;
  const url=art?.url || coverUrl({...row,artwork_id:art?.file_id || row.artwork_id});
  const audio=assets.audio;
  const editable=sample || editClient===row.cliente_id;
  return '<section class="asset-section"><div class="cover-frame">'+(url?'<img alt="Cover artwork" src="'+esc(url)+'">':'<span>No artwork</span>')+'</div><div><h2>Artwork</h2>'+
    (art?'<p>'+esc(art.name)+' · '+esc(art.properties?.width||'—')+' × '+esc(art.properties?.height||'—')+'</p>':'')+
    (editable?'<label class="picker">Choose JPEG<input type="file" data-upload="artwork" accept="image/jpeg,.jpg,.jpeg"></label>':'')+
    (entity==='recording'?'<h2>Audio master</h2><p>'+ (audio?esc(audio.name)+' · '+esc(audio.properties?.codec||audio.properties?.status||'Pending inspection'):'No audio uploaded.')+'</p>'+
      (editable?'<label class="picker">Choose audio file<input type="file" data-upload="audio"></label>':''):'')+
    '<output aria-live="polite" id="assetStatus"></output></div></section>';
}

async function jsonPost(endpoint,payload) {
  const r=await fetch('api/'+endpoint,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  if (!r.ok) {
    const err=await r.json().catch(()=>({}));
    throw Error(err.error || 'The request could not be completed.');
  }
  return r;
}

function bindAssets(entity,row,assets,tracks=[]) {
  const owner=row[entity==='release'?'uscita_id':'registrazione_id'];
  const feedback=$('assetStatus');
  $('body').querySelectorAll('[data-upload]').forEach(input=>{
    input.onchange=async()=>{
      const file=input.files[0];
      if (!file) return;
      const kind=input.dataset.upload;
      feedback.textContent='Uploading '+file.name+'…';
      input.disabled=true;
      try {
        if (sample) {
          const values=demoMedia.get(owner)||{};
          if (kind==='artwork') {
            const img=await createImageBitmap(file);
            const bytes=new Uint8Array(await file.slice(0,3).arrayBuffer());
            if (bytes[0]!==255 || bytes[1]!==216 || bytes[2]!==255) throw Error('Select a JPEG image.');
            if (values.artwork?.url) URL.revokeObjectURL(values.artwork.url);
            row.demo_cover=URL.createObjectURL(file);
            values.artwork={name:file.name,url:row.demo_cover,properties:{width:img.width,height:img.height}};
            img.close();
          } else values.audio={name:file.name,properties:{status:'Local preview'}};
          demoMedia.set(owner,values);
        } else {
          const query=new URLSearchParams({entity,owner,kind,name:file.name});
          const r=await fetch('api/media?'+query,{method:'POST',body:file});
          const result=await r.json();
          if (!r.ok) throw Error(result.error||'Upload failed.');
          if (kind==='artwork') row.artwork_id=result.file_id;
        }
        await load();
        await details(row);
        if ($('assetStatus')) $('assetStatus').textContent=sample?'Updated in this preview.':'Original received · queued for archive.';
      } catch(error) {
        feedback.textContent=error.message;
        input.disabled=false;
      }
    };
  });
  if ($('editRelease')) $('editRelease').onclick=()=>releaseEditor(row,tracks,assets.distribution || {});
  if ($('ernTest')) $('ernTest').onclick=()=>packageForm(row);
}

function packageForm(row) {
  modal('Prepare DDEX test package','<form id="packageForm"><p>ERN 4.3.2 · Subscription streaming · WAV PCM 16/24-bit or FLAC and JPEG artwork.</p><div class="fields"><label>Sender DPID<input name="sender" required placeholder="PADPIDA…"></label><label>Recipient DPID<input name="recipient" required placeholder="PADPIDA…"></label></div><div class="fields"><label>Test territory<input name="territory" required minlength="2" maxlength="2" placeholder="IT"></label><label>Deal start date<input name="start" type="date" required></label></div><output></output><button class="primary">Download test package</button></form>');
  const form=$('packageForm');
  form.elements.start.value=row.data_uscita||'';
  form.onsubmit=async e=>{
    e.preventDefault();
    const out=form.querySelector('output');
    if (!editClient) {out.textContent='Open the staging editor to build a package from uploaded originals.';return}
    const button=form.querySelector('button');
    button.disabled=true;
    out.textContent='Preparing XML and verifying resources…';
    try {
      const r=await jsonPost('ern-test',{...Object.fromEntries(new FormData(form)),release_id:row.uscita_id});
      const a=document.createElement('a');
      a.href=URL.createObjectURL(await r.blob());
      a.download='OMA-'+row.uscita_id+'-test.zip';
      a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),60000);
      out.textContent='Test package prepared. No delivery has been sent.';
    } catch (error) {out.textContent=error.message}
    finally {button.disabled=false}
  };
}

function releaseEditor(existing=null,tracks=[],distribution={}) {
  modal(existing?'Edit release':'New release','<form id="releaseForm"><label>Release title<input name="title" required></label><div class="fields"><label>Release type<select name="type"><option>Album</option><option>EP</option><option>Single</option></select></label><label>Barcode<input name="barcode"></label><label>Release date<input type="date" name="date"></label></div><div class="fields"><label>Release artist<input name="artist"></label><label>Label<input name="label"></label><label>Genre<input name="genre"></label></div><h2>Tracklist</h2><label>Find recordings by title, ID or ISRC<input type="search" id="findTrack" autocomplete="off"></label><div id="matches"></div><ol id="ordered"></ol><output></output><button class="primary">Save release</button></form>');
  const f=$('releaseForm');
  const releaseId=existing?.uscita_id||crypto.randomUUID();
  const ordered=tracks.map(t=>({recording:t.registrazione_id,title:t.titolo,disc:t.disco||1}));
  for (const [k,v] of Object.entries({title:existing?.titolo,type:existing?value(existing,'formato'):'Album',barcode:existing?.upc_ean,date:existing?.data_uscita,label:existing?.etichetta,...distribution})) {
    if (f.elements[k]) f.elements[k].value=v||'';
  }
  function draw(){
    const list=$('ordered');
    list.replaceChildren();
    ordered.forEach((t,index)=>{
      const li=document.createElement('li');
      const name=document.createElement('span');name.textContent=t.title+' · '+t.recording;
      const disc=document.createElement('input');disc.type='number';disc.min=1;disc.value=t.disc;disc.ariaLabel='Disc for '+t.title;
      disc.oninput=()=>{t.disc=Number(disc.value)};
      li.append(name,document.createTextNode(' Disc '),disc);
      for(const [text,delta] of [['Move up',-1],['Move down',1],['Remove',0]]){
        const b=document.createElement('button');b.type='button';b.textContent=text;
        b.disabled=delta!==0 && !ordered[index+delta];
        b.onclick=()=>{ordered.splice(index,1);if(delta)ordered.splice(index+delta,0,t);draw()};
        li.append(b);
      }
      list.append(li);
    });
  }
  draw();
  let sequence=0;
  $('findTrack').oninput=async e=>{
    const term=e.target.value.trim(),ticket=++sequence,box=$('matches');box.replaceChildren();
    if (!term) return;
    try {
      const matches=sample?fixture.Recordings.filter(r=>[r.titolo,r.isrc_normalized,r.registrazione_id].some(v=>v.toLowerCase().includes(term.toLowerCase())) && (!existing || r.cliente_id===existing.cliente_id)):
        (await api('recordings',{q:term,cliente_id:editClient||$('client').value,limit:10})).items;
      if(ticket!==sequence)return;
      for(const r of matches.slice(0,10)){const b=document.createElement('button');b.type='button';b.textContent='Add '+r.titolo+' · '+r.isrc_normalized;
        b.onclick=()=>{ordered.push({recording:r.registrazione_id,title:r.titolo,disc:ordered.at(-1)?.disc||1});draw()};box.append(b)}
    }catch{box.textContent='Recording search is unavailable.'}
  };
  f.onsubmit=async e=>{
    e.preventDefault();
    if(!editClient){f.querySelector('output').textContent='Open the staging editor to save this release.';return}
    try {
      await jsonPost('releases',{...Object.fromEntries(new FormData(f)),release_id:releaseId,expected_version:existing?.version||0,tracks:ordered});
      $('detail').close();navigate('Catalog','Products');$('search').value=releaseId;await load();
      const saved=await api('releases/'+encodeURIComponent(releaseId),{cliente_id:editClient});
      await details(saved.release);
    } catch(error){f.querySelector('output').textContent=error.message}
  };
}
