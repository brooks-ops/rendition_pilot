const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('frontend/bpp-account-card.js','utf8').replace('return {load,reset,eligible,auto,access,','return {save,finish,render,printHtml,attachPrintConfirmation,_setup:(s)=>Object.assign(state,s),load,reset,eligible,auto,access,');
function fixture(fail=false,completeFail=false,pdfFail=false){
  const pdfRequests=[];
  const status={},reserve={},note={},rows=[],fields=[{dataset:{cardField:'business_name'},value:'Business <One>'}];
  const root={addEventListener(){},querySelectorAll:s=>s==='[data-card-field]'?fields:s==='[data-card-segment]'?rows:[],querySelector:s=>s==='[data-card-status]'?status:s==='[data-card-reserve]'?reserve:note};
  let printCalls=0;const popup={print(){printCalls++;},closed:false,addEventListener(){},document:{getElementById:()=>({addEventListener(event,callback){callback();},contentWindow:{focus(){},print(){printCalls++;}}}),querySelectorAll:()=>[],body:{},write(html){this.html=html;},close(){}},close(){this.closed=true;}};
  const context={document:{getElementById:()=>root},window:{open:()=>popup},atob:s=>Buffer.from(s,'base64').toString('binary'),Uint8Array,Blob,URL:{createObjectURL:()=> 'blob:test',revokeObjectURL(){}},console};
  vm.createContext(context);vm.runInContext(source+';globalThis.api=BppAccountCard;',context);
  const item={id:'1',source_table:'bpp_intelligence_items',work_claim:{mine:true},status:'NEW'};
  let saves=0,completions=0;
  context.api._setup({seq:1,dirty:true,card:{version:0,sections:[],data:{},district_name:'LCAD'},options:{selected:()=>item,complete:async i=>{assert.equal(i.id,'1');completions++;if(completeFail)throw Error('Completion failed');},send:async(path,payload)=>{if(path.endsWith('/pdf')){pdfRequests.push(payload);if(pdfFail)throw Error('PDF offline');return {pdf_base64:'JVBERi0xLjQK',filename:'card.pdf'};}saves++;if(fail)throw Error('Save failed');return {version:1,saved_at:'2026-10-28T12:00:00Z'};}}});
  return {api:context.api,popup,status,root,fields,rows,item,pdfRequests,printCalls:()=>printCalls,saves:()=>saves,completions:()=>completions};
}
test('finish saves first and exports a saved, escaped worksheet',async()=>{
  const f=fixture();await f.api.finish();assert.equal(f.saves(),1);assert.equal(f.api.isDirty(),false);
  assert.match(f.popup.document.html,/Saved /);assert.match(f.popup.document.html,/Business &lt;One&gt;/);assert.match(f.popup.document.html,/Save as PDF/);assert.equal(f.popup.closed,false);assert.equal(f.completions(),1);
});
test('failed save preserves dirty edits and closes export window',async()=>{
  const f=fixture(true);await f.api.finish();assert.equal(f.api.isDirty(),true);assert.equal(f.popup.closed,true);assert.equal(f.popup.document.html,undefined);assert.equal(f.status.textContent,'Save failed');assert.equal(f.completions(),0);
});

test('completion failure retains saved card and printable copy for retry',async()=>{
 const f=fixture(false,true);await f.api.finish();assert.equal(f.api.isDirty(),false);assert.equal(f.popup.closed,false);assert.equal(f.completions(),1);assert.match(f.status.textContent,/review was not completed: Completion failed/);
});

test('finish for later saves and completes without opening output',async()=>{
 const f=fixture();await f.api.finish(true);assert.equal(f.saves(),1);assert.equal(f.completions(),1);assert.equal(f.popup.document.html,undefined);
});
test('batch output contains every selected saved card with page breaks',async()=>{
 const f=fixture();const card=name=>({district_name:'LCAD',saved_at:'2026-10-28',sections:[{title:'Business',fields:[{name:'business_name',label:'DBA'}]}],data:{business_name:name,segments:[]}});
 await f.api.batchPrint([card('First & Co'),card('Second <Co>')]);
 assert.match(f.popup.document.html,/First &amp; Co/);assert.match(f.popup.document.html,/Second &lt;Co&gt;/);assert.match(f.popup.document.html,/break-before:page/);assert.equal((f.popup.document.html.match(/class="batch-card"/g)||[]).length,2);
});

test('print confirmation requires an explicit successful acknowledgement',async()=>{
 const f=fixture();let calls=0;let box;
 const win={document:{querySelectorAll:()=>[],createElement:()=>({setAttribute(){},append(...children){this.children=children;}}),body:{prepend(el){box=el;}}}};
 f.api.attachPrintConfirmation(win,async()=>{calls++;if(calls===1)throw Error('Offline');});
 assert.equal(calls,0);const [button,status]=box.children;
 await button.onclick();assert.equal(button.disabled,false);assert.equal(status.textContent,'Offline');
 await button.onclick();assert.equal(button.disabled,true);assert.match(status.textContent,/Confirmed/);
});


test('simple layout has one primary completion action and keeps extra saved fields editable',()=>{
 const f=fixture();const fields=[['business_name','Business / DBA name'],['legal_description','Legal description'],['sic','SIC'],['contact_phone','Contact phone'],['comments','Comments']].map(([name,label])=>({name,label,type:'text'}));
 f.api._setup({card:{sections:[{title:'Details',fields}],data:{business_name:'Shop & Co',contact_phone:'555-0100',comments:'Keep this',segments:[{flat_value:'0',valuation_method:'C',type_code:'F',appraisal_method:'Existing'}]},district_name:'LCAD',appraiser_entry_required:true}});
 f.api.render();const html=f.root.innerHTML;
 assert.match(html,/Verify the information/);assert.match(html,/Fill in the appraisal details/);assert.match(html,/Additional details \(optional\)/);
 assert.equal((html.match(/data-card-finish/g)||[]).length,1);assert.equal((html.match(/data-card-segment /g)||[]).length,1);
 for(const field of fields)assert.equal((html.match(new RegExp('data-card-field="'+field.name+'"','g'))||[]).length,1);
 assert.match(html,/555-0100/);assert.match(html,/Keep this/);assert.match(html,/value="Existing"/);
});

test('complete opens the print dialog only after a successful save and completion',async()=>{
 const f=fixture();await f.api.finish();assert.equal(f.saves(),1);assert.equal(f.completions(),1);assert.equal(f.printCalls(),1);
 const failed=fixture(false,true);await failed.api.finish();assert.equal(failed.printCalls(),0);
});

test('required appraisal blanks prevent completion and retain draft values',async()=>{
 const f=fixture();f.api._setup({card:{appraiser_entry_required:true,data:{},sections:[]}});
 f.fields.push({dataset:{cardField:'legal_description'},value:''},{dataset:{cardField:'sic'},value:'1111'});
 await f.api.finish();assert.equal(f.saves(),0);assert.equal(f.completions(),0);assert.equal(f.printCalls(),0);assert.match(f.status.textContent,/Enter value/);
});

test('legacy completed 1111 cards can batch print without workbook-only metadata',async()=>{
 const f=fixture();const data={business_name:'Reviewed 1111',sic:'1111',segments:[]};const card={profile:'lcad',data,sections:[],district_name:'LCAD'};
 let rendered;await f.api.batchPrint([card],null,async cards=>{rendered=cards;return {pdf_base64:'JVBERi0xLjQK',filename:'card.pdf'};});assert.equal(rendered[0].data.sic,'1111');assert.match(f.popup.document.html,/Download PDF/);
});

for(const action of ['save','finish','later'])test(`1111 appraiser ${action} works without import-only duplicate tags`,async()=>{
 const f=fixture();f.fields.push({dataset:{cardField:'sic'},value:'1111'},{dataset:{cardField:'legal_description'},value:'Verified legal'});
 const values={flat_value:'0',valuation_method:'C',type_code:'F',appraisal_method:''};
 f.rows.push({querySelector(selector){return {value:values[selector.match(/data-segment-field="([^"]+)"/)[1]]};}});
 f.api._setup({card:{profile:'lcad',version:0,sections:[],data:{},district_name:'LCAD',appraiser_entry_required:true}});
 if(action==='save')assert.equal(await f.api.save(),true);else await f.api.finish(action==='later');
 assert.equal(f.saves(),1);assert.equal(f.completions(),action==='save'?0:1);assert.equal(f.printCalls(),action==='finish'?1:0);
 assert.doesNotMatch(f.status.textContent||'',/duplicate check/);
 if(action==='finish'){assert.equal(f.pdfRequests.length,1);assert.equal(f.pdfRequests[0].version,1);assert.match(f.popup.document.html,/card-pdf/);}
});

test('output uses every filled field, escapes values and omits unused valuation rows',()=>{
 const f=fixture();const card={sections:[{title:'Mailing',fields:[{name:'mailing_name',label:'Recipient'},{name:'comments',label:'Notes'}]}],district_name:'LCAD'};
 const html=f.api.printHtml(card,{business_name:'A',mailing_name:'Owner <One>',comments:'Verified & edited',segments:[{flat_value:'0',type_code:'F',valuation_method:'C',appraisal_method:''},{flat_value:'',type_code:'',valuation_method:'',appraisal_method:''}]});
 assert.match(html,/Owner &lt;One&gt;/);assert.match(html,/Verified &amp; edited/);assert.match(html,/Total value: \$0.00/);assert.equal((html.match(/<tr>/g)||[]).length,2);
});


test('TUG, Map and NBHD are in the visible parcel-code group, not optional details',()=>{
 const f=fixture();const fields=['tug','map_id','neighborhood','property_link'].map(name=>({name,label:name,type:'text'}));
 f.api._setup({card:{sections:[{title:'Property and codes',fields}],data:{tug:'1',map_id:'509',neighborhood:'0313',property_link:'R123',segments:[]},district_name:'LCAD'}});f.api.render();
 const html=f.root.innerHTML;assert.match(html,/R account and parcel codes/);
 for(const name of ['tug','map_id','neighborhood']){assert.equal((html.match(new RegExp('data-card-field="'+name+'"','g'))||[]).length,1);assert.ok(html.indexOf('data-card-field="'+name+'"')<html.indexOf('Additional details (optional)'));}
});


test('failed original PDF generation keeps the saved card open for retry and never completes it',async()=>{
 const f=fixture(false,false,true);f.api._setup({card:{profile:'lcad',version:0,sections:[],data:{},district_name:'LCAD'}});
 await f.api.finish();assert.equal(f.saves(),1);assert.equal(f.completions(),0);assert.equal(f.api.isDirty(),false);assert.equal(f.api.isSaving(),false);assert.equal(f.popup.closed,true);assert.match(f.status.textContent,/PDF unavailable: PDF offline/);
});

test('failed original PDF batch closes the empty output and reports the failure',async()=>{
 const f=fixture();await assert.rejects(f.api.batchPrint([{profile:'lcad',data:{}}],null,async()=>{throw Error('Unavailable version');}),/Unavailable version/);assert.equal(f.popup.closed,true);
});
