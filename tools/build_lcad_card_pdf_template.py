"""Rebuild the blank PDF from the exact 1111 Word template (developer tool).

Run from the repository root with LibreOffice on PATH. Office is needed only
when the source template changes, never on Render or an appraiser's computer.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json,subprocess,tempfile
from zipfile import ZipFile
from lxml import etree
from app.comptroller.lcad_1111 import render_cards,TEMPLATE


def build():
    with tempfile.TemporaryDirectory(prefix='lcad-card-template-') as directory:
        work=Path(directory);raw=render_cards([{'Appraiser':'BP1'}]);out=BytesIO()
        with ZipFile(BytesIO(raw)) as src,ZipFile(out,'w',compression=8) as dst:
            for entry in src.infolist():
                data=src.read(entry)
                if entry.filename=='word/document.xml':
                    tree=etree.fromstring(data);ns={'w':tree.nsmap['w']}
                    for node in tree.xpath('//w:t',namespaces=ns):
                        if (node.text or '').strip() in {'2500','JPS','BP1','1111','2027'}:node.text=''
                    data=etree.tostring(tree,xml_declaration=True,encoding='UTF-8')
                dst.writestr(entry.filename,data)
        source=work/'lcad_card_blank.docx';source.write_bytes(out.getvalue())
        subprocess.run(['soffice','--headless','-env:UserInstallation='+str((work/'office').as_uri()),'--convert-to','pdf','--outdir',str(work),str(source)],check=True)
        target=TEMPLATE.with_name('lcad_card_blank.pdf');target.write_bytes((work/target.name).read_bytes())
        target.with_suffix('.source.json').write_text(json.dumps({'source':TEMPLATE.name,'source_sha256':sha256(TEMPLATE.read_bytes()).hexdigest(),'normalized_by':'lcad_1111.render_cards','sample_values_removed':['2500','JPS','BP1','1111','2027'],'page_size':'US Letter'},indent=2)+'\n')
        print(target)


if __name__=='__main__':build()
