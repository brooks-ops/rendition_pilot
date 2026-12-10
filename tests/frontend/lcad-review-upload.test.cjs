const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const vm=require('node:vm');
function fixture(){
 const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,{disabled:false,value:'all',files:[{name:'review.xlsx',size:10}],innerHTML:'',textContent:'',replaceChildren(){this.innerHTML='';}});return elements.get(id);};
 let identity='admin',pending,downloads=[],calls=[];
 const payload={reference:{version:'v1',metrics:{accounts:19295},imported_at:'2026-12-10T17:00:00Z'},upload_digest:'hash',counts:{'Already Exists':1,'Needs Appraiser Review':1},excluded_1111:1,unknown_sic:0,repeated_rows:0,rows:[
 {sheet:'Review',row:2,business_name:'<script>',owner_name:'Owner',situs:'1 Main',status:'Already Exists',duplicate_status:'Already Exists',p_accounts:['P1'],warnings:[],bp_code:'BP1',appraiser_initials:'JPS',appraiser_label:'James'},
 {sheet:'Review',row:3,business_name:'=HYPERLINK("bad")',situs:'2 Main',property_id:'prop',target_user_id:'james',status:'Needs Appraiser Review',duplicate_status:'No Active P Match',p_accounts:[],warnings:['Check source']}]};
 const context={document:{getElementById:el},Blob};vm.createContext(context);vm.runInContext(fs.readFileSync('frontend/lcad-review-upload.js','utf8')+';this.upload=LcadReviewUpload;',context);
 context.upload.configure({api:async(action,body)=>{calls.push({action,body});return action.endsWith('/send')?{counts:{created:1,assigned:1}}:pending?await pending:payload;},read:async()=> 'data:x;base64,dGVzdA==',identity:()=>identity,isAdmin:()=>true,escape:v=>String(v??'').replaceAll('<','&lt;').replaceAll('>','&gt;'),download:(blob,name)=>downloads.push({blob,name})});
 context.upload.session(identity,true);
 return {context,el:id=>el('lcad-review-upload-'+id),payload,calls,downloads,delay(){pending=new Promise(resolve=>this.resolve=resolve);},switch(){identity='other';context.upload.session(identity,false);}};
}
test('Excel upload shows duplicate and appraiser review groups with source rows and escaped evidence',async()=>{
 const f=fixture();await f.el('check').onclick();assert.equal(f.calls[0].action,'lcad-review-upload/check');assert.equal(f.calls[0].body.file_base64,'dGVzdA==');
 assert.match(f.el('status').textContent,/19,295 active P accounts/);assert.match(f.el('status').textContent,/1 duplicates · 1 need appraiser review/);
 assert.match(f.el('results').innerHTML,/&lt;script&gt;/);assert.match(f.el('results').innerHTML,/BP1 · JPS/);
 f.el('filter').value='duplicates';f.el('filter').onchange();assert.ok(!f.el('results').innerHTML.includes('2 Main'));
 f.el('filter').value='review';f.el('filter').onchange();assert.ok(!f.el('results').innerHTML.includes('1 Main'));
 f.el('download').onclick();const csv=await f.downloads[0].blob.text();assert.match(csv,/P1/);assert.match(csv,/'=HYPERLINK/);assert.match(csv,/Needs Appraiser Review/);
});
test('file changes and session changes discard stale checks and disable exports',async()=>{
 const f=fixture();f.delay();const checking=f.el('check').onclick();await Promise.resolve();await Promise.resolve();
 f.el('file').onchange();f.resolve(f.payload);await checking;assert.equal(f.el('results').innerHTML,'');assert.equal(f.el('download').disabled,true);
 const g=fixture();g.delay();const other=g.el('check').onclick();await Promise.resolve();await Promise.resolve();g.switch();g.resolve(g.payload);await other;
 assert.equal(g.el('results').innerHTML,'');assert.equal(g.el('download').disabled,true);
});

test('sending uses the checked workbook/reference and invalidates on file change',async()=>{
 const f=fixture();await f.el('check').onclick();assert.equal(f.el('send').disabled,false);await f.el('send').onclick();
 assert.equal(f.calls[1].action,'lcad-review-upload/send');assert.equal(f.calls[1].body.reference_version,'v1');assert.equal(f.calls[1].body.upload_digest,'hash');
 assert.match(f.el('send-status').textContent,/created: 1/);f.el('file').onchange();assert.equal(f.el('send').disabled,true);
});
