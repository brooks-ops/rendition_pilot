const {test}=require('node:test');const assert=require('node:assert/strict');const fs=require('node:fs');const vm=require('node:vm');
const html=fs.readFileSync('frontend/index.html','utf8');const code=html.slice(html.indexOf('    function downloadBase64('),html.indexOf('    function pdfFileNameFromAccount('));
function fixture(){const events=[],revoked=[],timers=[];let number=0;const context={atob,Uint8Array,Blob,URL:{createObjectURL:blob=>{context.blob=blob;return 'blob:word-'+(++number);},revokeObjectURL:url=>revoked.push(url)},setTimeout:(fn,ms)=>timers.push({fn,ms}),document:{body:{appendChild:link=>events.push('attached')},createElement:()=>({click(){events.push('clicked');},remove(){events.push('removed');}})}};vm.createContext(context);vm.runInContext(code,context);return {context,events,revoked,timers};}
test('Word file uses a Blob URL and leaves an explicit Save link usable after async preparation',async()=>{
 const f=fixture(),link={dataset:{downloadUrl:'blob:old'},hidden:true,click(){f.events.push('clicked');}};
 const url=f.context.downloadBase64('UEsDBA==','cards.docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document',link);
 assert.equal(url,'blob:word-1');assert.equal(link.hidden,false);assert.equal(link.href,url);assert.equal(link.download,'cards.docx');assert.match(link.textContent,/Save Word file/);
 assert.deepEqual(f.revoked,['blob:old']);assert.equal(f.timers.length,0);
 assert.deepEqual([...new Uint8Array(await f.context.blob.arrayBuffer())],[80,75,3,4]);assert.match(f.context.blob.type,/wordprocessingml/);
});
test('ordinary downloads attach the anchor before clicking and do not revoke the URL immediately',()=>{
 const f=fixture();f.context.downloadBase64('UEsDBA==','cards.docx');assert.deepEqual(f.events,['attached','clicked','removed']);assert.equal(f.revoked.length,0);assert.equal(f.timers[0].ms,60000);
});
