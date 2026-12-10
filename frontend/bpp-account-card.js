/* LCAD field worksheet; drafts remain on the existing intelligence item. */
const BppAccountCard = (() => {
  let state={seq:0,card:null,dirty:false,saving:false,finishing:false,options:null};
  const root=()=>document.getElementById('intel-account-card');
  const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const segmentFields=[['valuation_method','Value method'],['type_code','Type code'],['flat_value','Value ($)'],['appraisal_method','Appraisal method']];
  const key=item=>item?`${item.source_table}:${item.id}`:'';
  function eligible(item) { return item?.signal_type==='new_business'||(item?.signal_type==='county_clerk_dba'&&(item.raw?.filing_type==='ASSUMED NAME'||item.resolution==='NEW_ACCOUNT_NEEDED')); }
  function auto(item) { return item?.signal_type==='new_business'||item?.resolution==='NEW_ACCOUNT_NEEDED'||(item?.signal_type==='county_clerk_dba'&&item.classification==='DBA_POTENTIAL_NEW_BUSINESS'); }
  function reset() { state={...state,seq:state.seq+1,card:null,dirty:false,saving:false,finishing:false};root().replaceChildren(); }
  function read() {
    const data={};root().querySelectorAll('[data-card-field]').forEach(el=>data[el.dataset.cardField]=el.value);
    data.segments=[...root().querySelectorAll('[data-card-segment]')].map(row=>Object.fromEntries(segmentFields.map(([name])=>[name,row.querySelector(`[data-segment-field="${name}"]`).value])));
    return data;
  }
  function total(data) {
    const amounts=data.segments.map(r=>r.flat_value).filter(v=>v.trim()!=='');
    if(!amounts.length)return null;
    if(amounts.some(v=>!Number.isFinite(Number(v))))return 'Invalid value';
    return (amounts.reduce((sum,v)=>sum+Math.round(Number(v)*100),0)/100).toFixed(2);
  }
  function totalLabel(data) { const n=total(data);return n===null?'Not entered':n==='Invalid value'?n:Number(n).toLocaleString('en-US',{style:'currency',currency:'USD'}); }
  function message(text,error=false) { const el=root().querySelector('[data-card-status]');if(el){el.textContent=text;el.className='status '+(error?'error':'');} }
  function access() {
    if(!state.card)return;
    const item=state.options.selected(),mine=!!item?.work_claim?.mine,closed=['RESOLVED','DISMISSED'].includes(item?.status);
    root().querySelectorAll('input,textarea,select,[data-card-save],[data-card-finish],[data-card-defer],[data-card-copy],[data-card-today],[data-card-add],[data-card-remove]').forEach(el=>el.disabled=!mine||closed||state.saving||state.finishing);
    const reserve=root().querySelector('[data-card-reserve]');reserve.hidden=mine||closed;reserve.disabled=!!item?.work_claim||state.saving||state.finishing;
    root().querySelector('[data-card-edit-note]').textContent=closed?'Completed review · worksheet is read-only.':mine?'Editing your reserved account.':item?.work_claim?'Read-only while another appraiser works on this account.':'Start editing to reserve this account.';
  }
  function fieldHtml(f,d,required=false) {
    const id='account-card-'+f.name;
    const input=f.name==='new_value'?`<select id="${id}" data-card-field="${f.name}"><option value="">Not entered</option>${['Y','N'].map(v=>`<option value="${v}" ${d[f.name]===v?'selected':''}>${v==='Y'?'Yes':'No'}</option>`).join('')}</select>`:f.type==='textarea'||f.name==='legal_description'?`<textarea id="${id}" data-card-field="${f.name}" rows="2" maxlength="${f.name==='comments'?4000:500}">${esc(d[f.name])}</textarea>`:`<input id="${id}" data-card-field="${f.name}" type="${f.type}" ${f.type==='number'?'min="1900" max="2200" step="1"':''} maxlength="500" value="${esc(d[f.name])}">`;
    return `<div class="field ${f.type==='textarea'||['legal_description','situs_address','mailing_name','mailing_address'].includes(f.name)?'account-card-wide':''}"><label for="${id}">${esc(f.label)}${required?' <span class="account-card-required">Required</span>':''}</label>${input}${f.name==='last_inspected'?'<button type="button" class="secondary" data-card-today>Use today</button>':''}</div>`;
  }
  function render() {
    const c=state.card,d=c.data,fields=c.sections.flatMap(s=>s.fields);
    const primary=['business_name','owner_contact','mailing_name','situs_address','situs_city','situs_state','situs_zip','mailing_address','mailing_city','mailing_state','mailing_zip','property_link','tax_year','appraiser','appraiser_code','legal_description','sic'];
    const group=(names)=>names.map(name=>fields.find(f=>f.name===name)).filter(Boolean).map(f=>fieldHtml(f,d,c.appraiser_entry_required&&['legal_description','sic'].includes(f.name))).join('');
    const segments=d.segments;
    root().innerHTML=`<div class="account-card-heading"><div><h3>New account card</h3><p class="subtle">${esc(c.district_name)} · Verify, fill in, then print.</p></div><div class="button-row"><button type="button" data-card-reserve>Start editing</button><button type="button" class="secondary" data-card-print>Preview card</button></div></div>
      <p class="subtle" data-card-edit-note></p>
      ${c.existing_accounts?.length?`<div class="status warn">Possible existing BPP accounts: ${esc(c.existing_accounts.join(', '))}. Check these before finishing a new card.</div>`:''}
      <section class="account-card-section"><h4><span class="account-card-step">1</span> Verify the information</h4><p class="subtle">Check the pulled details and correct anything that is wrong. Empty fields have not been supplied.</p>
      <div class="account-card-grid">${group(['business_name','owner_contact','property_link','tax_year','appraiser','appraiser_code'])}</div>
      <div class="account-card-addresses"><div><h5>Business location</h5><div class="account-card-grid">${group(['situs_address','situs_city','situs_state','situs_zip'])}</div></div><div><h5>Mailing address</h5><p class="subtle">Confirm where this business receives mail.</p><button type="button" class="secondary" data-card-copy>Same as business location</button><div class="account-card-grid">${group(['mailing_name','mailing_address','mailing_city','mailing_state','mailing_zip'])}</div></div></div></section>
      <section class="account-card-section"><h4><span class="account-card-step">2</span> Fill in the appraisal details</h4><p class="subtle">Enter the legal description, SIC, value, value method and type code.${c.appraiser_entry_required?' These are required to complete this review.':''}</p><div class="account-card-grid">${group(['legal_description','sic'])}</div>
      <div class="account-card-segments">${segments.map((row,i)=>`<div data-card-segment class="account-card-valuation"><div class="account-card-heading"><h5>${i===0?'Account value':'Additional value '+(i+1)}</h5>${segments.length>1?`<button type="button" class="secondary" data-card-remove="${i}" aria-label="Remove value ${i+1}">Remove</button>`:''}</div><div class="account-card-grid">${[['flat_value','Value ($)'],['valuation_method','Value method'],['type_code','Type code']].map(([name,label])=>`<div class="field"><label for="card-segment-${i}-${name}">${label}${c.appraiser_entry_required?' <span class="account-card-required">Required</span>':''}</label><input id="card-segment-${i}-${name}" aria-label="Value ${i+1} ${label}" data-segment-field="${name}" ${name==='flat_value'?'type="number" step="0.01"':'type="text" maxlength="80"'} value="${esc(row[name])}"></div>`).join('')}</div><details><summary>Additional appraisal method (optional)</summary><div class="field"><label for="card-segment-${i}-appraisal_method">Appraisal method</label><input id="card-segment-${i}-appraisal_method" data-segment-field="appraisal_method" maxlength="80" value="${esc(row.appraisal_method)}"></div></details></div>`).join('')}</div>
      <div class="account-card-total"><button type="button" class="secondary" data-card-add>Add another value</button><strong>Total value: <span data-card-total>${totalLabel(d)}</span></strong></div></section>
      <details class="account-card-section"><summary>Additional details (optional)</summary><p class="subtle">Contacts, property codes, permits and comments. Existing information is kept even when this section is closed.</p>${c.sections.map(section=>{const extra=section.fields.filter(f=>!primary.includes(f.name));return extra.length?`<h5>${esc(section.title)}</h5><div class="account-card-grid">${extra.map(f=>fieldHtml(f,d)).join('')}</div>`:'';}).join('')}</details>
      ${c.checks?.length?`<details class="intel-support"><summary>Source and account checks (${c.checks.length})</summary><div>${c.checks.map(check=>`<p>${esc(check)}</p>`).join('')}</div></details>`:''}
      <section class="account-card-section"><h4><span class="account-card-step">3</span> Complete the card</h4><p class="subtle">Complete saves your changes and marks this review complete. Choose a printer or Save as PDF in the print dialog. This does not create an account in CRS.</p><div class="button-row"><button type="button" data-card-finish>Complete &amp; print / PDF</button><button type="button" class="secondary" data-card-save>Save draft</button><button type="button" class="secondary" data-card-defer>Complete — print later</button></div></section>
      <div data-card-status role="status" class="status">${state.dirty?'Unsaved changes.':c.saved_at?'Saved '+esc(new Date(c.saved_at).toLocaleString())+'.':'Not saved yet. You can save a draft and return later.'}</div>`;
    access();
  }
  async function load(item,options) {
    const seq=++state.seq;state.options=options;state.key=key(item);state.card=null;state.dirty=false;
    root().classList.remove('hidden');root().textContent='Loading new-account card…';
    try {
      const result=await options.send('/api/admin/intelligence/account-card',{source_table:item.source_table,item_id:item.id});
      if(seq!==state.seq||key(options.selected())!==key(item))return;
      state.card=result.card;
      // Present one value by default, keeping every populated legacy segment.
      const rows=state.card.data.segments;
      const last=rows.reduce((last,row,i)=>Object.values(row).some(v=>String(v).trim()!=='')?i:last,-1);
      state.card.data.segments=rows.slice(0,Math.max(1,last+1));
      if(!state.card.data.segments.length)state.card.data.segments=[Object.fromEntries(segmentFields.map(([name])=>[name,'']))];
      render();
    } catch(error) { if(seq===state.seq){root().textContent='Account card unavailable: '+error.message;const retry=document.createElement('button');retry.type='button';retry.textContent='Retry card';retry.onclick=()=>load(item,options);root().appendChild(retry);} }
  }
  async function save() {
    if(!state.card||state.saving)return false;
    const item=state.options.selected(),seq=state.seq,data=read();state.saving=true;access();message('Saving card…');
    try {
      const result=await state.options.send('/api/admin/intelligence/account-card/save',{source_table:item.source_table,item_id:item.id,version:state.card.version,data});
      if(seq!==state.seq)return false;
      state.card={...state.card,data,version:result.version,saved_at:result.saved_at};state.dirty=false;message('Account card saved. Ready to print or save as PDF.');return true;
    } catch(error) { if(seq===state.seq)message(error.message,true);return false; }
    finally { if(seq===state.seq){state.saving=false;access();} }
  }
  const needsLcadBatch = (card, data) => card?.profile === 'lcad' && String(data?.sic || '').trim() === '1111' && !card.review_duplicate_checked;
  const batchMessage = 'This 1111 card needs a duplicate check. Use the 1111 workbook in BPP Intelligence before printing.';
  function print(existingWindow, savedOnly=false) {
    if(state.card && needsLcadBatch(state.card,savedOnly?state.card.data:read())){existingWindow?.close();message(batchMessage,true);return;}
    if(!state.card)return;const c=state.card,d=savedOnly?c.data:read(),win=existingWindow||window.open('','_blank');if(!win){message('Allow pop-ups to print this card.',true);return;}
    win.document.write(printHtml(c,d,state.dirty));win.document.close();win.document.querySelectorAll('[data-print-card]').forEach(button=>button.onclick=()=>win.print());
    if(!state.dirty&&c.version>0&&state.options.confirmPrinted){const id=state.options.selected().id,version=c.version,confirm=state.options.confirmPrinted;attachPrintConfirmation(win,()=>confirm(id,version));}
  }
  function lcadPrintBody(c,d,dirty) {
    const value=name=>esc(d[name])||'&nbsp;';
    const line=(label,name)=>`<div class="lcad-line"><span>${label}</span><b>${value(name)}</b></div>`;
    const address=(name,street,city,state,zip)=>`${value(name)}<br>${value(street)}<br>${[d[city],d[state],d[zip]].filter(Boolean).map(esc).join(' ')}`;
    const rows=d.segments.filter(r=>Object.values(r).some(v=>String(v).trim()!==''));
    while(rows.length<4)rows.push({});
    return `<div class="lcad-card"><header class="lcad-header"><div><strong>${esc(c.district_name)}</strong><div class="lcad-subtitle">Personal Property Field Review Worksheet</div><p>2109 Ave Q, PO BOX 10542, Lubbock, TX 79408</p><p>Voice: (806) 762-5000 Fax: (809)749-1236</p></div><div>${line('Property ID','property_id')}${line('Appraiser','appraiser')}<div class="lcad-year">Tax year: ${value('tax_year')}</div></div></header>
      ${dirty||!c.saved_at?'<p class="print-help lcad-draft">DRAFT - '+(dirty?'unsaved changes':'not saved')+'</p>':''}
      <div class="lcad-quadrants"><section class="lcad-quadrant"><h2>Mailing Name &amp; Address</h2><div class="lcad-address">${address('mailing_name','mailing_address','mailing_city','mailing_state','mailing_zip')}</div><div class="lcad-pair">${line('Map #','map_id')}${line('NHBD','neighborhood')}</div><div class="lcad-line"><span>Comments</span><b class="lcad-notes">${value('comments')}</b></div><div class="lcad-pair">${line('Property Link','property_link')}${line('Link Reason','link_reason')}</div></section>
      <section class="lcad-quadrant"><h2>Location Name &amp; Address (Situs)</h2><div class="lcad-address">${address('business_name','situs_address','situs_city','situs_state','situs_zip')}</div>${line('Owner name','owner_contact')}${line('Owner Phone','contact_phone')}${line('Contact Name','contact_name')}${line('Contact email','contact_email')}<div class="lcad-line"><span>Legal Description</span><b class="lcad-notes">${value('legal_description')}</b></div>${line('Tug','tug')}</section>
      <section class="lcad-quadrant lcad-codes"><div class="lcad-pair">${line('STPB Code','stpb_code')}${line('Last Inspected','last_inspected')}</div><div class="lcad-pair">${line('Appraiser','appraiser')}${line('SECTION',d.section?'section':'appraiser_code')}</div>${d.section&&d.appraiser_code&&d.section!==d.appraiser_code?line('Appraiser code','appraiser_code'):''}<div class="lcad-pair">${line('NBHD','neighborhood')}${line('SIC','sic')}</div>${line('Permit ID:','permit_id')}${line('Issued:','permit_issued')}${line('Sales tax ID:','sales_tax_id')}<div class="lcad-pair">${line('New Value: (Y/N)','new_value')}${line('New Val Yr','new_value_year')}</div></section>
      <section class="lcad-quadrant lcad-values"><table><thead><tr><th>Segments:</th><th>Val Meth</th><th>Type Code</th><th>Flat Value</th><th>Appr Method</th></tr></thead><tbody>${rows.map((r,i)=>`<tr><td>${i+1}</td>${segmentFields.map(([name])=>`<td>${esc(r[name])||'&nbsp;'}</td>`).join('')}</tr>`).join('')}</tbody></table><p class="lcad-total"><b>Total Value: ${totalLabel(d)}</b></p></section></div></div>`;
  }
  function printHtml(c,d,dirty=false) {
    const field=(label,value)=>`<div class="field"><b>${esc(label)}</b><div>${esc(value)||'—'}</div></div>`;
    return `<!doctype html><html><head><title>${esc(d.business_name)} — New account card</title><style>body{font:12px Arial;color:#182b27;margin:28px}h1{font-size:19px}h2{font-size:14px;border-bottom:1px solid #aaa;padding-bottom:5px;margin:18px 0 9px}.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.field{break-inside:avoid;white-space:pre-wrap;overflow-wrap:anywhere}.field b{font-size:10px;color:#555}table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccc;padding:7px;text-align:left}@media print{button,.print-help{display:none}body{margin:0;font-size:10px;line-height:1.2}h1{font-size:16px;margin:0 0 6px}h2{font-size:12px;margin:10px 0 5px;padding-bottom:3px}.grid{gap:6px 10px}.field b{font-size:9px}td,th{padding:4px}p{margin:7px 0}.section{break-inside:avoid}thead{display:table-header-group}}.lcad-card{font:10px Arial;color:#000}.lcad-header{display:grid;grid-template-columns:1fr 1fr;gap:40px;margin-bottom:20px;padding:0 12px}.lcad-header strong{display:block;border-bottom:1px solid #888;padding-bottom:7px;font-size:13px}.lcad-subtitle{margin:6px 0}.lcad-header p{font-size:9px}.lcad-year{margin:8px 0;text-align:right}.lcad-quadrants{display:grid;grid-template-columns:1fr 1fr;border:1px solid #777}.lcad-quadrant{padding:16px;border-right:1px solid #777;border-bottom:1px solid #777;min-width:0;break-inside:avoid}.lcad-quadrant:nth-child(even){border-right:0}.lcad-quadrant:nth-last-child(-n+2){border-bottom:0}.lcad-quadrant h2{font-size:11px;text-decoration:underline;border:0;margin:0 0 6px;padding:0;font-weight:400}.lcad-address{min-height:82px;line-height:1.5;overflow-wrap:anywhere;white-space:pre-wrap}.lcad-line{display:flex;align-items:baseline;gap:7px;margin:11px 0;min-width:0}.lcad-line>span{font-size:9px;flex-shrink:0}.lcad-line>b{border-bottom:1px solid #888;flex:1;min-width:0;min-height:12px;font-size:10px;font-weight:400;white-space:pre-wrap;overflow-wrap:anywhere}.lcad-line .lcad-notes{min-height:40px}.lcad-pair{display:grid;grid-template-columns:1fr 1fr;gap:15px}.lcad-codes{display:flex;flex-direction:column;justify-content:space-between}.lcad-values{padding-top:30px}.lcad-values table{table-layout:fixed;font-size:9px}.lcad-values td,.lcad-values th{padding:6px 3px;overflow-wrap:anywhere}.lcad-values th{border:0;font-weight:400}.lcad-values td{height:35px;border-color:#888}.lcad-total{text-align:right;margin-top:15px}.lcad-draft{font-weight:bold;color:#8c390b}@media print{.lcad-card{width:100%}.lcad-header{gap:28px}.lcad-quadrant{padding:14px}.lcad-values td{height:34px}.lcad-quadrant h2{font-size:10px;margin:0 0 6px}.lcad-header p{margin:8px 0}.lcad-draft{display:block!important;color:#000}}@page{size:letter;margin:.35in .4in}</style></head><body><button data-print-card>Print / save PDF</button><p class="print-help">Choose a printer, or select Save as PDF in the print dialog.</p>${c.profile==='lcad'?lcadPrintBody(c,d,dirty):`<h1>${esc(c.district_name)}</h1><p>Personal property new account card · ${dirty?'Unsaved draft':c.saved_at?'Saved '+esc(new Date(c.saved_at).toLocaleString()):'Draft'}</p>${c.sections.map(s=>`<section class="section"><h2>${esc(s.title)}</h2><div class="grid">${s.fields.map(f=>field(f.label,d[f.name])).join('')}</div></section>`).join('')}<section class="section"><h2>Valuation segments</h2><table><thead><tr><th>Segment</th>${segmentFields.map(([,label])=>`<th>${label}</th>`).join('')}</tr></thead><tbody>${d.segments.filter(r=>Object.values(r).some(v=>String(v).trim()!=='')).map((r,i)=>`<tr><td>${i+1}</td>${segmentFields.map(([name])=>`<td>${esc(r[name])||'—'}</td>`).join('')}</tr>`).join('')}</tbody></table><p><b>Total value: ${totalLabel(d)}</b></p></section>`}</body></html>`;
  }
  function attachPrintConfirmation(win,confirmPrinted) {
    win.document.querySelectorAll('[data-print-card]').forEach(button=>button.onclick=()=>win.print());
    const box=win.document.createElement('div');box.className='print-help';
    const button=win.document.createElement('button');button.textContent='I printed / saved this PDF';
    const status=win.document.createElement('p');status.setAttribute('role','status');status.textContent='After printing or saving successfully, confirm here to prevent duplicate printing.';
    box.append(button,status);win.document.body.prepend(box);
    button.onclick=async()=>{button.disabled=true;status.textContent='Saving print status…';try{await confirmPrinted();status.textContent='Confirmed: printed / PDF saved.';button.textContent='Printed / PDF saved';}catch(error){status.textContent=error.message;button.disabled=false;}};
  }
  function batchPrint(cards,confirmPrinted) {
    if(!cards.length)return;
    if(cards.some(card=>needsLcadBatch(card,card.data)))throw Error(batchMessage);
    const win=window.open('','_blank');if(!win)throw Error('Allow pop-ups to print the selected cards.');
    const documents=cards.map(c=>printHtml(c,c.data));
    const head=documents[0].split('<body>')[0].replace(/<title>.*?<\/title>/,'<title>Completed account cards</title>');
    const bodies=documents.map(html=>'<article class="batch-card">'+html.split('<body>')[1].split('</body>')[0]+'</article>').join('');
    win.document.write(head+'<style>@media print{.batch-card{break-before:page}.batch-card:first-child{break-before:auto}}</style><body>'+bodies+'</body></html>');win.document.close();win.document.querySelectorAll('[data-print-card]').forEach(button=>button.onclick=()=>win.print());
    if(confirmPrinted)attachPrintConfirmation(win,confirmPrinted);
  }
  async function finish(defer=false) {
    if(!state.card||state.saving||state.finishing)return;
    if(state.card.appraiser_entry_required){
      const data=read(),segments=data.segments.filter(r=>Object.values(r).some(v=>v.trim()!==''));
      if(!data.legal_description.trim()||!data.sic.trim()||!segments.length||segments.some(r=>!r.flat_value.trim()||!r.valuation_method.trim()||!r.type_code.trim())){
        message('Enter value, valuation method, legal description, type code and SIC before finishing. You can save a draft at any time.',true);return;
      }
    }
    if(!defer && needsLcadBatch(state.card,read())){message(batchMessage,true);return;}
    const seq=state.seq,options=state.options,item=options.selected(),win=defer?null:window.open('','_blank');
    if(!defer&&!win){message('Allow pop-ups to finish and print this card.',true);return;}
    if(win)win.document.body.textContent='Saving account card…';
    if(!await save()){win?.close();return;}
    if(seq!==state.seq||win?.closed){win?.close();return;}
    if(win)print(win,true);
    state.finishing=true;access();
    try { await options.complete(item,defer); }
    catch(error) { if(seq===state.seq)message('Card saved, but the review was not completed: '+error.message,true);return; }
    finally {if(seq===state.seq){state.finishing=false;access();}}
    if(win&&!win.closed){try{win.print();}catch{ /* The saved output still offers its print button. */ }}
  }
  document.getElementById('intel-account-card').addEventListener('input',()=>{if(!state.card)return;state.dirty=true;root().querySelector('[data-card-total]').textContent=totalLabel(read());message('Unsaved changes.');});
  document.getElementById('intel-account-card').addEventListener('click',async event=>{
    const button=event.target.closest('button');if(!button||!state.card)return;
    if(button.hasAttribute('data-card-save'))return save();
    if(button.hasAttribute('data-card-print'))return print();
    if(button.hasAttribute('data-card-finish'))return finish();
    if(button.hasAttribute('data-card-defer'))return finish(true);
    if(button.hasAttribute('data-card-copy')||button.hasAttribute('data-card-today')){
      const data=read();
      if(button.hasAttribute('data-card-copy')){
        const pairs=[['mailing_address','situs_address'],['mailing_city','situs_city'],['mailing_state','situs_state'],['mailing_zip','situs_zip']];
        if(pairs.some(([to,from])=>data[to]&&data[to]!==data[from])&&!window.confirm('Replace the current mailing details with the business location?'))return;
        pairs.forEach(([to,from])=>data[to]=data[from]);
      }else{const now=new Date();data.last_inspected=[now.getFullYear(),String(now.getMonth()+1).padStart(2,'0'),String(now.getDate()).padStart(2,'0')].join('-');}
      state.card.data=data;state.dirty=true;render();message('Details filled in. Review and save your changes.');return;
    }
    if(button.hasAttribute('data-card-reserve'))return state.options.reserve();
    if(button.hasAttribute('data-card-add')||button.hasAttribute('data-card-remove')){
      const data=read();if(button.hasAttribute('data-card-add')){if(data.segments.length>=20){message('Use at most 20 segments.',true);return;}data.segments.push(Object.fromEntries(segmentFields.map(([name])=>[name,''])));}else{const index=Number(button.dataset.cardRemove);if(Object.values(data.segments[index]).some(v=>v.trim()!=='')&&!window.confirm('Remove this value and its appraisal details?'))return;data.segments.splice(index,1);}
      state.card.data=data;state.dirty=true;render();
    }
  });
  return {load,reset,eligible,auto,access,batchPrint,isDirty:()=>state.dirty,isSaving:()=>state.saving||state.finishing};
})();
