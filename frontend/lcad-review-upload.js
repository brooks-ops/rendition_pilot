/* Same file -> shared active P check -> held duplicates / appraiser review flow as 1111. */
const LcadReviewUpload=(()=>{
  const el=id=>document.getElementById('lcad-review-upload-'+id);
  let options,owner,sequence=0,rows=[],checked=null;
  function clear(){sequence++;rows=[];checked=null;el('send').disabled=true;el('send-status').textContent='';el('file').value='';el('results').replaceChildren();el('status').textContent='';el('download').disabled=true;el('check').disabled=false;}
  function configure(config){options=config;
    el('file').onchange=()=>{sequence++;rows=[];checked=null;el('send').disabled=true;el('send-status').textContent='';el('results').replaceChildren();el('download').disabled=true;el('check').disabled=false;el('status').textContent='Run the account check for this workbook.';};
    el('filter').onchange=render;
    el('check').onclick=async()=>{
      const file=el('file').files[0];
      if(!file||!file.name.toLowerCase().endsWith('.xlsx')||file.size>32*1024*1024){el('status').textContent='Choose an .xlsx workbook up to 32 MB.';return;}
      const expected=options.identity(),seq=++sequence;rows=[];checked=null;el('send').disabled=true;el('send-status').textContent='';el('results').replaceChildren();el('download').disabled=true;el('check').disabled=true;
      el('status').textContent='Checking workbook against active P accounts and linked parcels…';
      try{
        const encoded=await options.read(file);if(seq!==sequence||expected!==options.identity())return;
        const data=await options.api('lcad-review-upload/check',{file_base64:encoded.split(',')[1]});
        if(seq!==sequence||expected!==options.identity())return;
        rows=data.rows;checked={file_base64:encoded.split(',')[1],filename:file.name,reference_version:data.reference.version,upload_digest:data.upload_digest};
        el('send').disabled=!(options.isAdmin()&&rows.some(r=>r.status==='Needs Appraiser Review'));
        el('status').textContent=`${rows.length} rows checked against ${data.reference.metrics.accounts.toLocaleString()} active P accounts (imported ${new Date(data.reference.imported_at).toLocaleString()}). R accounts found: ${rows.filter(r=>r.r_account).length} of ${rows.length}. ${data.counts['Already Exists']||0} duplicates · ${data.counts['Needs Appraiser Review']||0} need appraiser review · ${data.excluded_1111} SIC 1111 rows excluded · ${data.unknown_sic} missing SIC · ${data.repeated_rows} repeated workbook rows.`;
        el('download').disabled=!rows.length;render();
      }catch(error){if(seq===sequence&&expected===options.identity())el('status').textContent=error.message;}
      finally{if(seq===sequence&&expected===options.identity())el('check').disabled=false;}
    };
    el('send').onclick=async()=>{
      if(!checked||!options.isAdmin()||el('send').disabled)return;
      const expected=options.identity(),seq=sequence,payload=checked;
      el('send').disabled=true;el('send-status').textContent='Sending review accounts to BP appraisers…';
      try{
        const result=await options.api('lcad-review-upload/send',payload);
        if(seq!==sequence||expected!==options.identity())return;
        el('send-status').textContent=Object.entries(result.counts).map(([k,v])=>`${k.replaceAll('_',' ')}: ${v}`).join(' · ')+'. Assigned reviews are in each appraiser’s BPP Intelligence. Held rows remain in this workbook result.';
        if(options.onSent)await options.onSent();
      }catch(error){if(seq===sequence&&expected===options.identity()){el('send-status').textContent=error.message;el('send').disabled=false;}}
    };
    el('download').onclick=()=>{
      if(!rows.length)return;
      const fields=['sheet','row','status','duplicate_status','business_name','owner_name','situs','sic','p_accounts','r_account','r_accounts','parcel_candidates','parcel_match_basis','provided_r_account','tug','map_id','neighborhood','bp_code','appraiser_initials','appraiser_label','assignment_basis','reason','warnings','batch_duplicate'];
      const cell=v=>{let text=Array.isArray(v)?v.map(x=>typeof x==='object'?JSON.stringify(x):x).join(' | '):String(v??'');if(/^[\s]*[=+@-]/.test(text))text="'"+text;return '"'+text.replaceAll('"','""')+'"';};
      const csv='\ufeff'+[fields,...rows.map(r=>fields.map(f=>r[f]))].map(row=>row.map(cell).join(',')).join('\r\n');
      options.download(new Blob([csv],{type:'text/csv;charset=utf-8'}),'LCAD_Non1111_Account_Check.csv');
    };
  }
  function render(){
    const esc=options.escape,filter=el('filter').value;
    const shown=rows.filter(r=>filter==='all'||r.status===(filter==='duplicates'?'Already Exists':'Needs Appraiser Review'));
    el('results').innerHTML='<table><thead><tr><th>Workbook row / business</th><th>Result / active P accounts</th><th>Verified parcel codes</th><th>Suggested BP appraiser</th><th>Review evidence</th></tr></thead><tbody>'+shown.map(r=>`<tr><td>${esc(r.sheet)} · ${esc(r.row)}<br>${esc(r.business_name||r.owner_name||'Missing name')}<br>Owner: ${esc(r.owner_name||'Missing')}<br>${esc(r.situs||'Missing address')}<br>SIC: ${esc(r.sic||'Needs review')}</td><td><strong>${esc(r.status)}</strong><br>${esc(r.duplicate_status)}<br>${r.p_accounts.map(esc).join(', ')||'No matching P accounts'}</td><td>${esc((r.r_accounts||[]).join(', ')||r.r_account||'R-account research')}<br>${esc(r.parcel_match_basis==='CONFIRMED_ADDRESS_LINK'?'Confirmed alternate address':r.parcel_match_basis==='SHARED_BUILDING_CODES'?'Same building · shared parcel codes':r.parcel_match_basis?'Main building address':'')}<br>TUG: ${esc(r.tug||'Missing')} · Map: ${esc(r.map_id||'Missing')}<br>Neighborhood: ${esc(r.neighborhood||'Missing')}</td><td>${esc(r.bp_code||(r.property_id?'Needs BP rule':'Even split for R research'))} · ${esc(r.appraiser_initials||'')}<br>${esc(r.appraiser_label||'')}<br>${esc(r.assignment_basis)}</td><td>${esc(r.reason)}<br>${r.warnings.map(esc).join('<br>')}</td></tr>`).join('')+'</tbody></table>';
  }
  function session(identity,allowed){if(owner!==identity||!allowed)clear();owner=identity;el('send').hidden=!allowed||!options.isAdmin();}
  return {configure,session,clear};
})();
