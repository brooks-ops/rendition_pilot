const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const vm=require('node:vm');
const source=fs.readFileSync('frontend/index.html','utf8');
function setup(){
 const elements=new Map();
 const $=id=>{if(!elements.has(id))elements.set(id,{disabled:false,checked:false,textContent:'',innerHTML:'',files:[],listeners:{},classList:{toggle(){}},addEventListener(name,fn){this.listeners[name]=fn;}});return elements.get(id);};
 const calls=[];const ctx={$,appState:{auth:{district:{role:'admin',district_id:'eaf6d75a-6225-4a34-9d32-f372888c0470'}}},cadHtml:v=>String(v??'').replaceAll('<','&lt;').replaceAll('>','&gt;'),cadDate:v=>v||'unknown',cadApi:async(path,body)=>{calls.push([path,body]);if(path==='active-p-current')return{current:null,accounts:[]};if(path==='active-p-apply')return{status:'ACTIVE'};return{batch_id:'preview-1',import_date:'2026-12-10',summary:{tax_year:2027,unique_accounts:1,source_rows:1,repeated_p_count:0,missing_dba_and_owner_count:0,missing_situs_count:0,previous_unique_accounts:2,unique_count_change:-1},sample_accounts:[]};},FileReader:class{readAsDataURL(){this.result='data:application/octet-stream;base64,ABC';this.onload();}}};
 vm.createContext(ctx);vm.runInContext(source.slice(source.indexOf('    let activePPreview ='),source.indexOf('    function cadMapping()')),ctx);
 return {ctx,$,calls};
}
test('admin preview is required; full-export acknowledgement gates atomic apply; file change invalidates it',async()=>{
 const {ctx,$,calls}=setup();$('active-p-file').files=[{name:'full.xlsx',size:100}];
 await $('active-p-preview').listeners.click();
 assert.match($('active-p-preview-result').innerHTML,/Previous: 2 unique accounts; change: -1/);
 assert.equal($('active-p-apply').disabled,true);
 await $('active-p-apply').listeners.click();assert.equal(calls.length,1);
 $('active-p-confirm').checked=true;$('active-p-confirm').listeners.change();assert.equal($('active-p-apply').disabled,false);
 await $('active-p-apply').listeners.click();assert.equal(calls[1][0],'active-p-apply');assert.equal(calls[1][1].batch_id,'preview-1');
 assert.equal($('active-p-apply').disabled,true);assert.match($('active-p-preview-result').textContent,/activated/);
 await $('active-p-preview').listeners.click();$('active-p-file').listeners.change();assert.equal($('active-p-apply').disabled,true);
});
test('preview and current account rows escape imported names and addresses',()=>{
 const {ctx}=setup();const html=ctx.activePTable([{account_number:'P1',rows:[{DBA:'<script>bad</script>',PropertyAddress:'<img>',SitusAddress:'<svg>'}]}]);
 assert.ok(!html.includes('<script>'));assert.ok(!html.includes('<img>'));assert.match(html,/&lt;script&gt;/);
});
test('failed preview leaves activation disabled and LCAD scope controls screen visibility',async()=>{
 const {ctx,$}=setup();ctx.cadApi=async()=>{throw new Error('Upload failed');};$('active-p-file').files=[{name:'bad.xlsx',size:10}];
 await $('active-p-preview').listeners.click();assert.equal($('active-p-apply').disabled,true);assert.equal($('active-p-preview-result').textContent,'Upload failed');
 ctx.appState.auth.district.district_id='other';assert.equal(vm.runInContext('activePAllowed()',ctx),false);
 ctx.appState.auth.district.district_id='eaf6d75a-6225-4a34-9d32-f372888c0470';ctx.appState.auth.district.role='member';assert.equal(vm.runInContext('activePAllowed()',ctx),false);
});
