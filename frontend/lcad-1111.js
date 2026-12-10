/* LCAD's file-based 1111 reference and print workflow. */
const Lcad1111 = (() => {
  const byId = id => document.getElementById('lcad-1111-' + id);
  let checkedBatch, sessionOwner, clearSession, sampleDownloaded = false, readyCount = 0, reviewCount=0, reviewsSent=false;
  const counts = (rows, label) => rows.filter(row => row.status === label).length;
  function configure({api, read, download, escape, identity, onSent}) {
    const call = async (action, payload) => {
      const owner = identity();
      const result = await api('lcad-1111/' + action, payload);
      if (owner !== identity()) throw new Error('Your session changed.');
      return result;
    };
    async function execute(button, status, work) {
      if (button.disabled) return;
      button.disabled = true;
      status.textContent = 'Working…';
      try { await work(); }
      catch (error) { status.textContent = error.message; }
      finally {
        if (button === byId('sample')) button.disabled = !checkedBatch || readyCount === 0;
        else if (button === byId('print')) button.disabled = !checkedBatch || !sampleDownloaded || readyCount === 0;
        else if(button===byId('send-review'))button.disabled=!checkedBatch||reviewCount===0||reviewsSent;
        else button.disabled = false;
      }
    }
    async function fileData(input) {
      const file = input.files[0];
      if (!file || file.size > 32 * 1024 * 1024) throw new Error('Choose an Excel workbook up to 32 MB.');
      return (await read(file)).split(',')[1];
    }
    function clearDownload() {
      const link=byId('download');
      if(link.dataset.downloadUrl)URL.revokeObjectURL(link.dataset.downloadUrl);
      delete link.dataset.downloadUrl;link.hidden=true;link.removeAttribute('href');
    }
    function resetBatch() {
      clearDownload();
      checkedBatch = null;
      sampleDownloaded = false;
      readyCount = 0;reviewCount=0;reviewsSent=false;byId('send-review').disabled=true;byId('review-status').textContent='';
      byId('sample').disabled = byId('print').disabled = true;
      byId('results').replaceChildren();
      byId('batch-status').textContent = '';
      byId('download-help').textContent='Check the workbook, then download a sample card to enable the full batch.';
    }
    clearSession = () => {
      resetBatch();
      byId('panel').open = false;
      byId('batch-file').value = '';
      byId('reference').textContent = '';
    };
    function referenceLabel(reference) {
      return reference.metrics.accounts.toLocaleString() + ' active P accounts · Imported ' +
        new Date(reference.imported_at).toLocaleString();
    }
    function showReference(reference) {
      byId('reference').textContent = reference
        ? referenceLabel(reference)
        : 'No active P-account reference has been loaded. An admin must refresh it in Admin.';
    }
    byId('panel').addEventListener('toggle', async () => {
      if (!byId('panel').open) return;
      try {
        const result = await call('status');
        if (checkedBatch && checkedBatch.reference_version !== result.reference?.version) resetBatch();
        showReference(result.reference);
      } catch (error) {
        resetBatch();
        byId('reference').textContent = error.message;
      }
    });
    byId('batch-file').addEventListener('change', resetBatch);
    byId('check').onclick = () => execute(byId('check'), byId('batch-status'), async () => {
      resetBatch();
      const input = byId('batch-file'), selected = input.files[0];
      const file_base64 = await fileData(input);
      const result = await call('check', {file_base64});
      if (input.files[0] !== selected) return;
      const rows = result.rows;
      showReference(result.reference);
      readyCount = counts(rows, 'Ready to Print');reviewCount=counts(rows,'Needs Review');byId('send-review').disabled=reviewCount===0;
      checkedBatch = {file_base64, filename:selected?.name, reference_version: result.reference.version, upload_digest: result.upload_digest};
      byId('batch-status').textContent = `${counts(rows, 'Already Exists')} already exist · ${counts(rows, 'Needs Review')} need review · ${counts(rows, 'Ready to Print')} ready to print. ${referenceLabel(result.reference)}.`;
      byId('results').innerHTML = '<table><thead><tr><th>Sheet / row</th><th>Business</th><th>Situs</th><th>Result</th><th>P accounts</th><th>Reason</th></tr></thead><tbody>' +
        rows.map(row => '<tr>' + [row.sheet + ' / ' + row.row, row.name, row.situs, row.status, row.p_accounts.join(', '), row.reason]
          .map(value => '<td>' + escape(value) + '</td>').join('') + '</tr>').join('') + '</tbody></table>';
      byId('sample').disabled = readyCount === 0;
      byId('download-help').textContent=readyCount ? `${readyCount} cards are eligible. Download a sample first to enable the full batch.` : 'No cards are Ready to Print. Review the held rows below; they will not be included in a download.';
    });
    byId('send-review').onclick=()=>execute(byId('send-review'),byId('review-status'),async()=>{
      if(!checkedBatch||!reviewCount||reviewsSent)return;
      const checked=checkedBatch;
      byId('review-status').textContent='Sending Needs Review accounts to appraisers…';
      const result=await call('send-review',checked);
      if(checked!==checkedBatch)return;
      reviewsSent=true;
      byId('review-status').textContent=Object.entries(result.counts).map(([k,v])=>`${k.replaceAll('_',' ')}: ${v}`).join(' · ')+'. Review accounts are in their assigned appraisers’ BPP Intelligence.';
      if(onSent){try{await onSent();}catch{byId('review-status').textContent+=' Refresh BPP Intelligence to see the latest assignments.';}}
    });
    for (const id of ['sample', 'print']) byId(id).onclick = () => execute(byId(id), byId('batch-status'), async () => {
      if (!checkedBatch) {byId('batch-status').textContent='Check the workbook before preparing a download.';return;}
      if (id === 'print' && !sampleDownloaded) {byId('batch-status').textContent='Download the sample card first to enable the full batch.';return;}
      byId('batch-status').textContent='Preparing the Word file… This may take a few seconds.';
      const checked = checkedBatch;
      const sample = id === 'sample';
      const result = await call('print', {...checked, sample});
      if (checked !== checkedBatch) return;
      download(result.document_base64, sample ? 'LCAD_1111_Sample.docx' : 'LCAD_1111_Ready_to_Print.docx',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document',byId('download'));
      if (sample) {
        sampleDownloaded = true;
        byId('print').disabled = false;
        byId('download-help').textContent='Sample prepared. If it did not download, use the Save Word file link below. Then check the sample and download the full batch.';
      }
      byId('batch-status').textContent = sample ? 'Sample file prepared. Open it and compare with the field worksheet before downloading the batch.'
        : `Prepared ${result.count} Ready to Print cards. If the download did not start, click Save Word file below.`;
    });
  }
  function session(owner, isLcad) {
    if (owner !== sessionOwner || !isLcad) clearSession?.();
    const firstAccess = owner !== sessionOwner;
    sessionOwner = owner;
    byId('panel').hidden = !isLcad;
    if (isLcad && firstAccess) byId('panel').open = true;
  }
  return {configure, session};
})();
