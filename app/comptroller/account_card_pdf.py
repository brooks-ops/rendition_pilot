"""Fill the original LCAD/1111 card, never an HTML approximation.

The blank PDF is an offline render of the same normalized Word grid used by
lcad_1111.render_cards. Runtime needs no Office process or network conversion.
"""
from pathlib import Path
from io import BytesIO
import fitz
from .account_card_form import validate,total

TEMPLATE=Path(__file__).with_name('templates')/'lcad_card_blank.pdf'
# PDF points in the retained template. These are writing areas, not recreated borders.
BOXES={
 'property_id':(351,24,548,42),'appraiser_top':(351,57,548,72),
 'mailing':(52,137,294,215),'situs':(314,137,548,215),
 'map_id':(103,242,175,256),'neighborhood_top':(240,242,290,256),
 'comments':(103,270,290,315),'property_link':(103,330,175,353),
 'contact_phone':(428,227,548,241),'contact_name':(428,257,548,271),
 'legal_description':(428,286,548,314),'tug':(351,334,425,348),
 'stpb_code':(103,415,143,430),'last_inspected':(240,415,290,430),
 'appraiser':(103,471,175,485),'section':(240,471,290,485),
 'neighborhood':(103,516,175,530),'sic':(240,516,290,530),
 'permit_id':(103,560,290,576),'permit_issued':(85,590,290,606),
 'new_value_year':(240,668,290,683),'total':(479,668,515,685),
}
SEGMENT_X=[(351,425),(429,472),(476,511),(515,548)]
SEGMENT_Y=[(467,507),(511,551),(556,596),(600,640)]


def render_many(cards):
    """Render saved versions or explicit draft previews. Keep overflow on continuation pages."""
    output=fitz.open();template=fitz.open(TEMPLATE)
    for raw,draft in cards:
        data=validate({k:v for k,v in raw.items() if k!='additional_permit_date'});extra=[]
        segments=[r for r in data['segments'] if any(r.values())]
        groups=[segments[n:n+4] for n in range(0,len(segments),4)] or [[]]
        for group_number,group in enumerate(groups):
            page=output.new_page(width=612,height=792)
            page.show_pdf_page(page.rect,template,0)
            def write(label,value,box,size=9):
                if not value:return
                for font_size in (size,8,7):
                    shape=page.new_shape()
                    if shape.insert_textbox(fitz.Rect(box),str(value),fontsize=font_size,fontname='helv')>=0:
                        shape.commit();return
                # Do not clip names, comments or identifiers when the original box is too small.
                extra.append((label,str(value)))
                page.insert_textbox(fitz.Rect(box),'See continuation',fontsize=7,fontname='helv')
            address=lambda prefix,name:'\n'.join(filter(None,[data[name],data[prefix+'_address'],' '.join(filter(None,[data[prefix+'_city'],data[prefix+'_state'],data[prefix+'_zip']]))]))
            values={**data,'appraiser_top':data['appraiser'],'neighborhood_top':data['neighborhood'],
                'section':data['section'] or data['appraiser_code'],'mailing':address('mailing','mailing_name'),
                'situs':address('situs','business_name'),'total':total(data) or ''}
            for field,box in BOXES.items():write(field,values.get(field,''),box,8 if field=='total' else 9)
            if data['new_value'] in {'Y','N'}:
                page.draw_circle((127 if data['new_value']=='Y' else 150,675),7,color=(0,0,0),width=.7)
            # Preserve original four segment slots; continuation cards retain the same template.
            for row_index,row in enumerate(group):
                for field,(left,right) in zip(('valuation_method','type_code','flat_value','appraisal_method'),SEGMENT_X):
                    top,bottom=SEGMENT_Y[row_index];write(f'Value {group_number*4+row_index+1}: {field}',row[field],(left,top,right,bottom),9)
            if draft:page.insert_text((40,734),'DRAFT - not a completed account card',fontsize=9,color=(.6,0,0))
            if len(groups)>1:page.insert_text((40,749),f'Valuation page {group_number+1} of {len(groups)}',fontsize=8)
        # Facts without a slot in the original template remain available without altering its layout.
        for field in ('owner_contact','contact_email','sales_tax_id','tax_year'):
            if data[field]:extra.append((field,data[field]))
        if data['link_reason'] and data['link_reason']!='P-R':extra.append(('link_reason',data['link_reason']))
        if data['section'] and data['appraiser_code'] and data['section']!=data['appraiser_code']:extra.append(('appraiser_code',data['appraiser_code']))
        # Add small supplemental facts in the unused footer, keeping the supplied card untouched.
        footer=' | '.join(f'{label.replace("_"," ")}: {value}' for label,value in extra)
        if footer and len(footer)<450:
            shape=output[-1].new_shape()
            if shape.insert_textbox((40,705,562,730),footer,fontsize=7,fontname='helv')>=0:
                shape.commit();extra=[]
        if extra:
            # reportlab handles arbitrary-length flowable text without dropping overflow.
            from reportlab.platypus import SimpleDocTemplate,Paragraph,Spacer
            from reportlab.lib.styles import getSampleStyleSheet
            from xml.sax.saxutils import escape
            stream=BytesIO();styles=getSampleStyleSheet();story=[]
            story.append(Paragraph('New account card - continuation',styles['Heading2']))
            story.append(Paragraph(escape(data['business_name']),styles['BodyText']))
            for label,value in dict.fromkeys(extra):
                story.extend([Spacer(1,10),Paragraph(escape(label.replace('_',' ').title()),styles['Heading3']),Paragraph(escape(value).replace('\n','<br/>'),styles['BodyText'])])
            SimpleDocTemplate(stream,pagesize=(612,792)).build(story)
            continuation=fitz.open(stream=stream.getvalue(),filetype='pdf');output.insert_pdf(continuation);continuation.close()
    output.set_metadata({'title':'LCAD Personal Property Field Review Worksheet','author':'Lubbock Central Appraisal District'})
    payload=output.tobytes(garbage=3,deflate=True);output.close();template.close();return payload
