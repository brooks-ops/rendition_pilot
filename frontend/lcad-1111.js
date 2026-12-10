/* LCAD's file-based 1111 reference and print workflow. */
const Lcad1111 = (() => {
  const byId = id => document.getElementById('lcad-1111-' + id);
  let referencePreview, checkedBatch, sessionOwner, clearSession, sampleDownloaded = false;
  const counts = (rows, label) => rows.filter(row => row.status === label).length;
  function configure({api, read, download, escape, identity}) {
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
      finally { button.disabled = false; }
    }
    async function fileData(input) {
      const file = input.files[0];
      if (!file || file.size > 32 * 1024 * 1024) throw new Error('Choose an Excel workbook up to 32 MB.');
      return (await read(file)).split(',')[1];
    }
    function resetBatch() {
      checkedBatch = null;
      sampleDownloaded = false;
      byId('sample').disabled = byId('print').disabled = true;
      byId('results').replaceChildren();
      byId('batch-status').textContent = '';
    }
    clearSession = () => {
      resetBatch();
      referencePreview = null;
      byId('panel').open = false;
      byId('import-controls').hidden = true;
      byId('apply').disabled = true;
      for (const id of ['reference-file', 'date', 'batch-file']) byId(id).value = '';
      byId('reference').textContent = byId('import-status').textContent = '';
    };
    function showReference(reference) {
      byId('reference').textContent = reference
        ? 'Active CRS export as of ' + reference.source_as_of + ' · ' + reference.metrics.accounts.toLocaleString() + ' P accounts'
        : 'No active P-account reference has been loaded.';
    }
    byId('panel').addEventListener('toggle', async () => {
      if (!byId('panel').open) return;
      try {
        const result = await call('status');
        showReference(result.reference);
        byId('import-controls').hidden = !result.can_refresh;
      } catch (error) {
        byId('reference').textContent = error.message;
      }
    });
    for (const id of ['reference-file', 'date']) byId(id).addEventListener('change', () => {
      referencePreview = null;
      byId('apply').disabled = true;
      byId('import-status').textContent = '';
    });
    byId('batch-file').addEventListener('change', resetBatch);
    byId('preview').onclick = () => execute(byId('preview'), byId('import-status'), async () => {
      byId('apply').disabled = true;
      referencePreview = null;
      const input = byId('reference-file'), selected = input.files[0], source_as_of = byId('date').value;
      const file_base64 = await fileData(input);
      const result = await call('preview', {file_base64, source_as_of});
      if (input.files[0] !== selected || byId('date').value !== source_as_of) return;
      const metrics = result.metrics;
      const earlier = result.reference.metrics?.accounts;
      referencePreview = {file_base64, source_as_of, upload_digest: result.upload_digest,
        reference_version: result.reference.version || null};
      byId('import-status').textContent =
        `2027 · ${metrics.accounts.toLocaleString()} unique P accounts · ${metrics.repeated_accounts} repeated P numbers · ${metrics.missing_names} without DBA/owner · ${metrics.missing_situs} without usable situs` +
        (earlier == null ? '' : ` · Previous export: ${earlier.toLocaleString()} accounts`);
      byId('apply').disabled = false;
    });
    byId('apply').onclick = async () => {
      if (!referencePreview || !window.confirm('Activate this full CRS export as the LCAD P-account reference?')) return;
      await execute(byId('apply'), byId('import-status'), async () => {
        const result = await call('apply', referencePreview);
        showReference(result.reference);
        referencePreview = null;
        resetBatch();
        byId('import-status').textContent = 'Active P accounts refreshed.';
      });
      byId('apply').disabled = !referencePreview;
    };
    byId('check').onclick = () => execute(byId('check'), byId('batch-status'), async () => {
      resetBatch();
      const input = byId('batch-file'), selected = input.files[0];
      const file_base64 = await fileData(input);
      const result = await call('check', {file_base64});
      if (input.files[0] !== selected) return;
      const rows = result.rows;
      checkedBatch = {file_base64, reference_version: result.reference.version, upload_digest: result.upload_digest};
      byId('batch-status').textContent = `${counts(rows, 'Already Exists')} already exist · ${counts(rows, 'Needs Review')} need review · ${counts(rows, 'Ready to Print')} ready to print. CRS export as of ${result.reference.source_as_of}.`;
      byId('results').innerHTML = '<table><thead><tr><th>Sheet / row</th><th>Business</th><th>Situs</th><th>Result</th><th>P accounts</th><th>Reason</th></tr></thead><tbody>' +
        rows.map(row => '<tr>' + [row.sheet + ' / ' + row.row, row.name, row.situs, row.status, row.p_accounts.join(', '), row.reason]
          .map(value => '<td>' + escape(value) + '</td>').join('') + '</tr>').join('') + '</tbody></table>';
      byId('sample').disabled = counts(rows, 'Ready to Print') === 0;
    });
    for (const id of ['sample', 'print']) byId(id).onclick = () => execute(byId(id), byId('batch-status'), async () => {
      if (!checkedBatch || (id === 'print' && !sampleDownloaded)) return;
      const checked = checkedBatch;
      const sample = id === 'sample';
      const result = await call('print', {...checked, sample});
      if (checked !== checkedBatch) return;
      download(result.document_base64, sample ? 'LCAD_1111_Sample.docx' : 'LCAD_1111_Ready_to_Print.docx',
        'application/vnd.openxmlformats-officedocument.wordprocessingml.document');
      if (sample) {
        sampleDownloaded = true;
        byId('print').disabled = false;
      }
      byId('batch-status').textContent = sample ? 'Sample downloaded. Compare it with the field worksheet before downloading the batch.'
        : `Downloaded ${result.count} Ready to Print cards.`;
    });
  }
  function session(owner, isLcad) {
    if (owner !== sessionOwner || !isLcad) clearSession?.();
    sessionOwner = owner;
    byId('panel').hidden = !isLcad;
  }
  return {configure, session};
})();
