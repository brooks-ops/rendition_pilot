/* Assigned new-account work; all writes use existing reservations/card handlers. */
const NewAccounts=(()=>{
  const el=id=>document.getElementById('new-accounts-'+id);
  let options,owner,seq=0,rows=[],kind='new';
  function clear(){seq++;rows=[];kind='new';for(const id of ['total','waiting','started','research'])el(id).textContent=0;el('refresh').disabled=false;el('tab-new').textContent='New Accounts (0)';el('tab-1111').textContent='1111’s (0)';el('results').replaceChildren();el('status').textContent='';el('search').value='';el('filter').value='';el('assignee').innerHTML='<option value="">All appraisers</option>';el('assignee').value='';if(options)options.onItems([]);}
  function configure(config){options=config;el('refresh').onclick=load;for(const id of ['filter','assignee'])el(id).onchange=render;el('search').oninput=render;
    for(const value of ['new','1111'])el('tab-'+value).onclick=()=>{kind=value;render();};
  }
  async function load(){
    const current=++seq,identity=options.identity();el('refresh').disabled=true;el('status').textContent='Loading assigned new accounts…';
    try{
      const data=await options.api('new-accounts');if(current!==seq||identity!==options.identity())return false;
      rows=data.items;options.onItems(rows);
      const prior=el('assignee').value,esc=options.escape;
      el('assignee').innerHTML='<option value="">All appraisers</option><option value="UNASSIGNED">Unassigned</option>'+data.assignees.map(p=>`<option value="${esc(p.id)}">${esc(p.label)}</option>`).join('');
      el('assignee').value=prior;
      if(!data.assignees.some(p=>p.id===prior)&&prior!=='UNASSIGNED')el('assignee').value='';
      el('assignee-field').hidden=!data.is_admin;
      el('scope').textContent=data.own_assignments_only?'Your assigned new accounts and 1111’s. Open an account to review, fill the card and mark it complete.':'All assigned new accounts and 1111’s. Filter by appraiser to check their workload.';
      el('status').textContent='';render();return true;
    }catch(error){if(current===seq){rows=[];options.onItems([]);el('results').replaceChildren();el('status').textContent=error.message;}return false;}
    finally{if(current===seq)el('refresh').disabled=false;}
  }
  function filtered(withKind=true){const assignee=el('assignee').value,status=el('filter').value,search=el('search').value.trim().toLowerCase();
    return rows.filter(i=>(!withKind||i.new_account_kind===kind)&&(!assignee||(assignee==='UNASSIGNED'?!i.assigned_to:i.assigned_to===assignee))&&(!status||i.status===status)&&(!search||[i.business_name,i.legal_name,i.source_address,i.property_account_number,i.matched_account_number].join(' ').toLowerCase().includes(search)));
  }
  function render(){const esc=options.escape,items=filtered(),all=filtered(false);
    for(const value of ['new','1111']){el('tab-'+value).textContent=(value==='1111'?"1111’s":"New Accounts")+` (${all.filter(i=>i.new_account_kind===value).length})`;el('tab-'+value).setAttribute('aria-pressed',kind===value?'true':'false');el('tab-'+value).classList.toggle('secondary',kind!==value);}
    el('total').textContent=items.length;el('waiting').textContent=items.filter(i=>i.status==='NEW').length;el('started').textContent=items.filter(i=>i.status==='IN_REVIEW').length;el('research').textContent=items.filter(i=>i.r_account_research).length;
    if(!items.length){el('results').innerHTML='<p class="subtle">No assigned accounts match this tab and these filters.</p>';return;}
    el('results').innerHTML='<table><thead><tr><th>Business / address</th><th>Review work</th><th>R accounts / parcel codes</th><th>Appraiser</th><th>Status</th><th></th></tr></thead><tbody>'+items.map(i=>{
      const evidence=i.raw?.evidence||{},codes=evidence.card_defaults||{},accounts=(evidence.r_account_candidates||[]).map(p=>p.r_account).filter(Boolean);
      const r=accounts.length?accounts.join(', '):i.property_account_number||'';
      return `<tr><td><strong>${esc(i.business_name||i.legal_name||'Unnamed business')}</strong><br>${esc(i.source_address||'Address not supplied')}<br>${esc(i.source_city||'')} ${esc(i.source_zip||'')}</td><td>${i.r_account_research?'R-account research':i.new_account_kind==='1111'?"1111’s review":'New account review'}<br>${esc(i.source_label||i.source||'')}<br>${esc(evidence.original_1111_reason||'')}</td><td>${esc(r||'Find the R account')}<br>TUG: ${esc(i.tug||codes.tug||'—')} · Map: ${esc(i.map_id||codes.map_id||'—')}<br>Neighborhood: ${esc(i.neighborhood||codes.neighborhood||'—')}</td><td>${esc(i.assignee_label||'Unassigned')}<br>${esc(codes.appraiser_code||'')} ${esc(codes.appraiser||'')}</td><td>${i.status==='IN_REVIEW'?'In progress':'Not started'}${i.has_saved_card?'<br>Card draft saved':''}${i.work_claim?'<br>'+esc(i.work_claim.mine?'Reserved by you':'Reserved by another appraiser'):''}</td><td><button type="button" data-new-account-id="${esc(i.id)}">Review account</button></td></tr>`;
    }).join('')+'</tbody></table>';
    el('results').querySelectorAll('[data-new-account-id]').forEach(button=>button.onclick=async()=>{button.disabled=true;button.textContent='Opening…';try{await options.open(button.dataset.newAccountId);}catch(error){el('status').textContent=error.message;}finally{button.disabled=false;button.textContent='Review account';}});
  }
  function session(identity,allowed){if(owner!==identity||!allowed)clear();owner=identity;}
  return {configure,session,load,visibleItems:()=>filtered()};
})();
