const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const vm=require('node:vm');
function fixture(){
 const elements=new Map();const byId=id=>{if(!elements.has(id))elements.set(id,{disabled:false,hidden:false,open:false,dataset:{},removeAttribute(){},classList:{toggle(){}},click(){this.clicked=true;},scrollIntoView(){this.scrolled=true;},focus(){this.focused=true;},value:'',files:[],textContent:'',innerHTML:'',listeners:{},addEventListener(event,fn){this.listeners[event]=fn;},replaceChildren(){this.innerHTML='';}});return elements.get(id);};
 const context={document:{getElementById:byId},console};vm.createContext(context);vm.runInContext(fs.readFileSync('frontend/lcad-1111.js','utf8')+';this.workflow=Lcad1111;',context);
 let version='v1',rows=[{sheet:'1111',row:2,name:'Example',situs:'1 Main',status:'Ready to Print',p_accounts:[],reason:''}],owner='admin';const calls=[],downloads=[];
 context.workflow.configure({api:async(action,payload)=>{
  calls.push([action,payload]);const reference={version,imported_at:'2026-12-10T17:26:39Z',metrics:{accounts:19295}};
  if(action==='lcad-1111/status')return {reference};
  if(action==='lcad-1111/check')return {reference,rows,upload_digest:'digest'};
  if(action==='lcad-1111/send-review')return {counts:{created:1,assigned:1,research_BP1:1}};
  if(action==='lcad-1111/print')return {document_base64:'document',count:1};
  throw Error('unexpected '+action);
 },read:async()=>'data:application/octet-stream;base64,ABC',download:(...args)=>downloads.push(args),escape:String,identity:()=>owner});
 context.workflow.session(owner,true);
 return {context,el:id=>byId('lcad-1111-'+id),calls,downloads,refresh:()=>version='v2',setRows:value=>rows=value,noReady:()=>rows=[],switchUser:()=>{owner='other';context.workflow.session(owner,false);}};
}
test('1111 shows shared imported count and requires check then sample before batch download',async()=>{
 const f=fixture();f.el('panel').open=true;await f.el('panel').listeners.toggle();
 assert.match(f.el('reference').textContent,/19,295 active P accounts · Imported/);
 assert.equal(f.el('sample').disabled,true);assert.equal(f.el('print').disabled,true);
 f.el('batch-file').files=[{name:'review.xlsx',size:12}];await f.el('check').onclick();
 assert.equal(f.el('sample').disabled,false);assert.equal(f.el('print').disabled,true);
 await f.el('print').onclick();assert.equal(f.calls.filter(c=>c[0]==='lcad-1111/print').length,0);
 await f.el('sample').onclick();assert.equal(f.el('print').disabled,false);
 await f.el('print').onclick();assert.equal(f.downloads.length,2);
 assert.equal(f.calls.at(-1)[1].reference_version,'v1');assert.equal(f.calls.at(-1)[1].upload_digest,'digest');
 assert.ok(f.calls.every(c=>!c[0].endsWith('/preview')&&!c[0].endsWith('/apply')));
});
test('refreshing the shared reference or selecting another workbook invalidates checked results',async()=>{
 const f=fixture();f.el('batch-file').files=[{size:12}];await f.el('check').onclick();await f.el('sample').onclick();
 f.refresh();f.el('panel').open=true;await f.el('panel').listeners.toggle();
 assert.equal(f.el('print').disabled,true);assert.equal(f.el('sample').disabled,true);
 await f.el('check').onclick();assert.equal(f.calls.at(-1)[0],'lcad-1111/check');
 f.el('batch-file').listeners.change();assert.equal(f.el('sample').disabled,true);
});
test('no printable rows and a changed user keep print controls blocked',async()=>{
 const f=fixture();f.noReady();f.el('batch-file').files=[{size:12}];await f.el('check').onclick();
 assert.equal(f.el('sample').disabled,true);assert.equal(f.el('print').disabled,true);
 f.switchUser();assert.equal(f.el('panel').hidden,true);assert.equal(f.el('batch-file').value,'');assert.equal(f.el('print').disabled,true);
});

test('LCAD card tools stay inside BPP Intelligence without sidebar shortcuts',()=>{
 const f=fixture();assert.equal(f.el('panel').hidden,false);assert.equal(f.el('panel').open,true);
 f.switchUser();assert.equal(f.el('panel').hidden,true);
 const html=fs.readFileSync('frontend/index.html','utf8');
 assert.ok(!html.includes('id="lcad-1111-tab"'));
 assert.ok(!html.includes('id="lcad-review-tab"'));
 assert.ok(!html.includes('id="view-lcad-review"'));
 const start=html.indexOf('id="view-intelligence"'),end=html.indexOf('id="view-mailing"');
 for(const id of ['lcad-review-panel','lcad-1111-panel'])assert.ok(html.indexOf('id="'+id+'"')>start && html.indexOf('id="'+id+'"')<end);
});

test('1111 sends only the checked Needs Review workflow with a stable snapshot and clears on file change',async()=>{
 const f=fixture();f.setRows([{sheet:'1111',row:2,name:'Review business',situs:'1 Main',status:'Needs Review',p_accounts:['P1'],reason:'Check duplicate'}]);
 f.el('batch-file').files=[{name:'1111.xlsx',size:12}];await f.el('check').onclick();
 assert.equal(f.el('send-review').disabled,false);await f.el('send-review').onclick();
 const sent=f.calls.find(c=>c[0]==='lcad-1111/send-review');assert.equal(sent[1].reference_version,'v1');assert.equal(sent[1].filename,'1111.xlsx');
 assert.match(f.el('review-status').textContent,/assigned: 1/);assert.equal(f.el('send-review').disabled,true);
 f.el('batch-file').listeners.change();assert.equal(f.el('send-review').disabled,true);
});
test('1111 does not offer review delivery for a Ready to Print-only batch',async()=>{
 const f=fixture();f.el('batch-file').files=[{size:12}];await f.el('check').onclick();
 assert.equal(f.el('send-review').disabled,true);await f.el('send-review').onclick();
 assert.ok(!f.calls.some(c=>c[0]==='lcad-1111/send-review'));
});
