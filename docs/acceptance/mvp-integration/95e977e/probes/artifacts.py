"""Generate and validate real FILE-03 artifacts from the previous Work event."""
from pathlib import Path
import csv,hashlib,json,sys
def main():
 d=Path(__file__).resolve().parents[1]
 a=json.loads((d/'public/cloud.json').read_text())
 h=a['observations']['steps']['auditHistory']['result']
 r=h['runs'][0]
 x=a['observations']['steps']['auditTask']['result']['last_run_result']
 assert r['planned_at']==x['utc'] and r['status']=='ok'
 out=Path(sys.argv[2])
 out.mkdir(parents=True,exist_ok=True)
 title='Sellrum Full QA'
 heading='CLOUD-04  /  Work'
 facts={'Сборка':a['candidate'][:7],'Версия':str(r['version']),'Запуск':str(x['sequence']),'Размер в байтах':str(x['bytes']),'Плановое время UTC':x['utc'],'Статус':r['status'],'Идентификатор запуска':r['run_id']}
 def f(ext):return out/('Sellrum-CLOUD-04-95e977e.'+ext)
 if sys.argv[1]=='generate':
    from docx import Document
    from docx.shared import Pt
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from pptx import Presentation
    from pptx.util import Inches,Pt as Size
    from pptx.dml.color import RGBColor
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    word=Document()
    word.add_heading(title,0)
    word.add_heading(heading,1)
    table=word.add_table(rows=0,cols=2)
    table.style='Light Shading Accent 1'
    for k,v in facts.items():
        row=table.add_row()
        for cell,txt in zip(row.cells,[k,v]):
            cell.paragraphs[0].add_run(txt).font.size=Pt(10)
    word.save(f('docx'))
    excel=Workbook()
    tab=excel.active
    tab.title='CLOUD-04'
    tab.append(['Показатель','Значение'])
    for k,v in facts.items():tab.append([k,v])
    tab.freeze_panes='A2'
    tab.column_dimensions['A'].width=32
    tab.column_dimensions['B'].width=52
    for row in tab:
        tab.row_dimensions[row[0].row].height=22
        for c in row:
            c.font=Font(name='Calibri',size=11,color='FFFFFF' if c.row==1 else '183946',bold=c.row==1)
            c.fill=PatternFill('solid',fgColor='145361' if c.row==1 else ('EDF4F7' if c.row%2==0 else 'FFFFFF'))
    excel.save(f('xlsx'))
    pres=Presentation()
    pres.slide_width=Inches(13.333)
    slide=pres.slides.add_slide(pres.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb=RGBColor.from_string('102C3C')
    def place(txt,l,t,w,pt,color):
        frame=slide.shapes.add_textbox(Inches(l),Inches(t),Inches(w),Inches(.5)).text_frame
        r=frame.paragraphs[0].add_run()
        r.text=txt
        r.font.name='Calibri'
        r.font.size=Size(pt)
        r.font.color.rgb=RGBColor.from_string(color)
    place(title,.7,.35,8,32,'FFFFFF')
    place(heading,9.3,.52,3.8,19,'61D5C9')
    for i,(k,v) in enumerate(facts.items()):
        place(k,.7,1.52+.75*i,4.7,18,'A3C4D8')
        place(v,5.25,1.52+.75*i,7.8,18,'FFFFFF')
    pres.save(f('pptx'))
    pdfmetrics.registerFont(TTFont('D','/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'))
    pdf=Canvas(str(f('pdf')),pagesize=(595,842),invariant=True)
    pdf.setTitle(title)
    pdf.setFillColorRGB(.04,.18,.23)
    pdf.rect(0,700,595,142,fill=1,stroke=0)
    pdf.setFillColorRGB(1,1,1)
    pdf.setFont('D',25);pdf.drawString(40,771,title)
    pdf.setFont('D',13);pdf.drawString(40,733,heading)
    for i,(k,v) in enumerate(facts.items()):
        y=647-i*79
        pdf.setFillColorRGB(.1,.37,.45);pdf.setFont('D',10);pdf.drawString(40,y,k)
        pdf.setFillColorRGB(.04,.18,.23);pdf.setFont('D',14);pdf.drawString(40,y-24,v)
    pdf.save()
    f('json').write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n')
    with f('csv').open('w',newline='') as stream:csv.writer(stream).writerows(facts.items())
    f('txt').write_text('\n'.join(k+' — '+v for k,v in facts.items())+'\n')
    print(json.dumps({p.name:{'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'size':p.stat().st_size} for p in sorted(out.glob('Sellrum-CLOUD-04-95e977e.*'))}))
 else:
    from docx import Document
    from pptx import Presentation
    from openpyxl import load_workbook
    import fitz
    assert dict(tuple(c.text for c in row.cells) for row in Document(f('docx')).tables[0].rows)==facts
    assert dict(list(load_workbook(f('xlsx'),read_only=True).active.values)[1:])==facts
    texts=[shape.text for shape in Presentation(f('pptx')).slides[0].shapes]
    assert all(t in texts for pair in facts.items() for t in pair)
    with fitz.open(f('pdf')) as pdf:
        assert len(pdf)==1 and all(t in pdf[0].get_text() for pair in facts.items() for t in pair)
    assert json.loads(f('json').read_text())==facts and dict(csv.reader(f('csv').open()))==facts
    assert dict(t.split(' — ',1) for t in f('txt').read_text().splitlines())==facts
    print('7 formats, 7 actual fields each, content OK')
if __name__=='__main__':main()
