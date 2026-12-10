const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const vm=require('node:vm');
function fixture(){
 const elements=new Map();const el=id=>{if(!elements.has(id))elements.set(id,{value:'',innerHTML:'',textContent:'',disabled:false,hidden:false,classList:{toggle(){}},setAttribute(){},replaceChildren(){this.innerHTML='';},querySelectorAll(){return [];}});return elements.get(id);};
 let identity='staff',items=[],pending,resolve;
 const payload={is_admin:false,own_assignments_only:true,assignees:[{id:'me',label:'Me'}],items:[
 {id:'new',source_table:'bpp_intelligence_items',new_account_kind:'new',business_name:'<script>',source_address:'6405 Indiana',status:'NEW',assigned_to:'me',assignee_label:'Me',raw:{}},
 {id:'1111',source_table:'bpp_intelligence_items',new_account_kind:'1111',business_name:'1111 business',source_address:'11804 University',status:'IN_REVIEW',assigned_to:'me',r_account_research:true,assignee_label:'Me',raw:{evidence:{card_defaults:{appraiser_code:'BP3',appraiser:'LRP'}}}}]};
 const context={document:{getElementById:el}};vm.createContext(context);vm.runInContext(fs.readFileSync('frontend/new-accounts.js','utf8')+';this.page=NewAccounts;',context);
 context.page.configure({api:async()=>pending?await pending:payload,identity:()=>identity,onItems:rows=>items=rows,escape:v=>String(v??'').replaceAll('<','&lt;').replaceAll('>','&gt;'),open:async()=>{}});
 context.page.session(identity,true);
 return {context,payload,el:id=>el('new-accounts-'+id),items:()=>items,delay(){pending=new Promise(r=>resolve=r);},resolve(){resolve(payload);},switch(){identity='other';context.page.session(identity,true);}};
}
test('New Accounts and 1111 tabs show only their filtered work and own-scope controls',async()=>{
 const f=fixture();await f.context.page.load();assert.match(f.el('results').innerHTML,/&lt;script&gt;/);assert.ok(!f.el('results').innerHTML.includes('1111 business'));
 assert.equal(f.el('assignee-field').hidden,true);assert.equal(f.el('total').textContent,1);
 f.el('tab-1111').onclick();assert.match(f.el('results').innerHTML,/1111 business/);assert.match(f.el('results').innerHTML,/R-account research/);assert.equal(f.el('research').textContent,1);
 assert.equal(f.context.page.visibleItems()[0].id,'1111');
 f.el('filter').value='NEW';f.el('filter').onchange();assert.equal(f.context.page.visibleItems().length,0);
});
test('admin appraiser filters apply to both tabs and session changes discard late results',async()=>{
 const f=fixture();f.payload.is_admin=true;f.payload.own_assignments_only=false;await f.context.page.load();assert.equal(f.el('assignee-field').hidden,false);
 f.el('assignee').value='other';f.el('assignee').onchange();assert.equal(f.context.page.visibleItems().length,0);
 const g=fixture();g.delay();const loading=g.context.page.load();g.switch();g.resolve();await loading;
 assert.equal(g.items().length,0);assert.equal(g.el('results').innerHTML,'');
});
