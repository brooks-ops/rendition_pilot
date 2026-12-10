/* Review existing queue items; workflow writes stay in their existing handlers. */
const LcadReview = (() => {
  const el=id=>document.getElementById('lcad-review-'+id);
  let options,rows=[],queueItems=[],timer,owner,sequence=0;
  function clear(){sequence++;rows=[];queueItems=[];clearTimeout(timer);owner=null;if(options)options.onItems([]);el('results').replaceChildren();el('status').textContent='';el('run').textContent='';el('refresh').disabled=false;el('assign').disabled=false;}
  function configure(config){options=config;el('refresh').onclick=load;el('filter').onchange=render;
    el('assign').onclick=async()=>{
      if(!options.isAdmin())return;
      el('assign').disabled=true;
      try{await options.api('lcad-review/assign');await poll();}
      catch(error){el('run').textContent=error.message;el('assign').disabled=false;}
    };
  }
  async function poll(){
    const expected=options.identity();
    if(!options.isAdmin())return;
    const data=await options.api('lcad-review/status');if(expected!==options.identity())return;
    const run=data.run;if(!run)return;
    el('run').textContent=`BP assignment run: ${run.status}. `+Object.entries(run.counts||{}).map(([k,v])=>`${k.replaceAll('_',' ')}: ${v}`).join(' · ')+(run.error?' · '+run.error:'');
    el('assign').disabled=run.status==='RUNNING';
    clearTimeout(timer);
    if(run.status==='RUNNING')timer=setTimeout(()=>poll().catch(error=>{el('run').textContent=error.message;}),5000);
  }
  async function load(){
    const seq=++sequence;owner=options.identity();const expected=owner;
    el('refresh').disabled=true;el('status').textContent='Checking active P accounts and parcel assignments…';
    el('assign').classList.toggle('hidden',!options.isAdmin());
    try{
      const data=await options.api('lcad-review/list');if(seq!==sequence||expected!==options.identity())return;
      rows=data.rows;queueItems=data.items;options.onItems(data.items);
      el('status').textContent=`${data.reference.metrics.accounts.toLocaleString()} active P accounts · ${rows.length} open leads · ${data.unknown_sic} need SIC review. `+Object.entries(data.counts).map(([k,v])=>`${k}: ${v}`).join(' · ');
      render();await poll();return true;
    }catch(error){if(seq===sequence)el('status').textContent=error.message;return false;}
    finally{if(seq===sequence)el('refresh').disabled=false;}
  }
  function render(){
    const esc=options.escape,filter=el('filter').value;
    const shown=rows.filter(r=>filter==='all'||(filter==='existing'?r.duplicate_status==='Already Exists':r.duplicate_status!=='Already Exists'));
    el('results').innerHTML='<table><thead><tr><th>Business / owner / SIC</th><th>Active P check</th><th>Parcel / codes</th><th>BP appraiser</th><th>Review</th></tr></thead><tbody>'+shown.map(r=>`<tr><td>${esc(r.business_name||'Unnamed business')}<br>${esc(r.owner_name||'Owner missing')}<br>SIC: ${esc(r.sic||'Needs review')} · NAICS: ${esc(r.naics||'Not supplied')}<br>${esc(r.situs||'Address missing')}</td><td>${esc(r.duplicate_status)}<br>${esc(r.p_accounts.join(', '))}</td><td>R account: ${esc((r.r_accounts||[]).join(', ')||r.r_account||'Needs match review')}<br>TUG: ${esc(r.tug||'Missing')} · Map: ${esc(r.map_id||'Missing')}<br>Neighborhood: ${esc(r.neighborhood||'Missing')}<br>${esc(r.property_match_status||'No parcel match')}</td><td>${esc(r.bp_code||'Needs assignment')} · ${esc(r.appraiser_initials||'')}<br>${esc(r.appraiser_label||'')}<br>Assigned login: ${esc(r.assigned_label||'Unassigned')}<br>${esc(r.assignment_reason)}<br>${r.started?'Work already started; ownership preserved.':''}</td><td>${r.warnings.map(esc).join('<br>')}<br><button type="button" class="secondary" data-review-id="${esc(r.id)}">Review account</button></td></tr>`).join('')+'</tbody></table>';
    el('results').querySelectorAll('[data-review-id]').forEach(button=>{button.onclick=()=>options.open(button.dataset.reviewId).catch(error=>{el('status').textContent=error.message;});});
  }
  function visibleItems(){const filter=el('filter').value;const ids=new Set(rows.filter(r=>filter==='all'||(filter==='existing'?r.duplicate_status==='Already Exists':r.duplicate_status!=='Already Exists')).map(r=>r.id));return queueItems.filter(i=>ids.has(i.id));}
  function session(identity,allowed){if(owner!==identity||!allowed)clear();owner=identity;}
  return {configure,load,clear,session,visibleItems};
})();
