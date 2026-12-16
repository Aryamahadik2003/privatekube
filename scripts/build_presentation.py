"""Build the six-minute class deck as an editable OOXML PowerPoint."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "Privacy_Policy_Firewall_Presentation.pptx"
W, H = 12192000, 6858000  # 16:9, EMU

NAVY = "12243A"
BLUE = "2274A5"
TEAL = "1F9D8B"
RED = "C5464C"
WHITE = "FFFFFF"
PALE = "EAF2F7"
GRAY = "486174"


def tx(text, x, y, w, h, size=24, color=NAVY, bold=False, align="l", link_slide=None):
    paras = []
    for line in text.split("\n"):
        link = '<a:hlinkClick r:id="rId2" action="ppaction://hlinksldjump"/>' if link_slide else ''
        paras.append(f'<a:p><a:pPr algn="{align}"/><a:r><a:rPr lang="en-US" sz="{size*100}" b="{1 if bold else 0}"><a:solidFill><a:srgbClr val="{color}"/></a:solidFill><a:latin typeface="Arial"/>{link}</a:rPr><a:t>{escape(line)}</a:t></a:r><a:endParaRPr lang="en-US"/></a:p>')
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{tx.n}" name="Text {tx.n}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/><a:ln><a:noFill/></a:ln></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr"/><a:lstStyle/>{"".join(paras)}</p:txBody></p:sp>')


tx.n = 10


def rect(x, y, w, h, fill, line=None, radius=False):
    rect.n += 1
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{rect.n}" name="Shape {rect.n}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
            f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
            f'<a:prstGeom prst="{"roundRect" if radius else "rect"}"><a:avLst/></a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill>'
            f'<a:ln w="12700"><a:solidFill><a:srgbClr val="{line or fill}"/></a:solidFill></a:ln></p:spPr></p:sp>')


rect.n = 100


def T(*args, **kwargs):
    tx.n += 1
    return tx(*args, **kwargs)


def slide(parts, dark=False):
    bg = NAVY if dark else WHITE
    xml = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"><p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val="{bg}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>{''.join(parts)}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'''
    return xml


def base(title, number):
    return [rect(0, 0, W, 90000, TEAL), T(title, 650000, 300000, 11000000, 800000, 34, NAVY, True),
            T(f"PRIVACY POLICY FIREWALL  •  DS 593  •  {number}", 650000, 6490000, 11000000, 200000, 11, GRAY)]


slides = []
slides.append(slide([
    rect(0, 0, 130000, H, TEAL),
    T("Privacy Policy Firewall\nfor Kubernetes", 800000, 1050000, 10300000, 2000000, 42, WHITE, True),
    T("Purpose based enforcement at deployment time", 820000, 3250000, 10200000, 500000, 23, "C4E9E6"),
    T("Laukik Rahul Khade  |  Arya Mahadik\nDS 593 Final Project · December 2026", 820000, 5300000, 10200000, 850000, 18, WHITE)
], True))

p = base("The problem: exposure can be transitive", 2)
p += [T("A public Service can expose sensitive data through several workloads.", 650000, 1280000, 10800000, 500000, 24, GRAY),
      rect(700000, 2500000, 2500000, 1050000, PALE, radius=True), T("Patient records\nmedical", 900000, 2690000, 2100000, 720000, 22, NAVY, True, "ctr"),
      T("→", 3300000, 2740000, 550000, 500000, 32, BLUE, True),
      rect(3900000, 2500000, 2100000, 1050000, PALE, radius=True), T("Database", 4050000, 2760000, 1800000, 450000, 22, NAVY, True, "ctr"),
      T("→", 6200000, 2740000, 550000, 500000, 32, BLUE, True),
      rect(6800000, 2500000, 1900000, 1050000, PALE, radius=True), T("Backend", 6930000, 2760000, 1650000, 450000, 22, NAVY, True, "ctr"),
      T("→", 8900000, 2740000, 550000, 500000, 32, BLUE, True),
      rect(9500000, 2500000, 2000000, 1050000, "FBE8E9", radius=True), T("Public ads\nadvertising", 9640000, 2660000, 1720000, 720000, 21, RED, True, "ctr"),
      T("The policy rejects the new path because medical ≠ advertising.", 730000, 4600000, 10800000, 720000, 27, RED, True)]
slides.append(slide(p))

p = base("A graph checks each proposed change", 3)
p += [T("1", 680000, 1430000, 550000, 550000, 28, TEAL, True), T("Declare purpose and dependencies", 1300000, 1430000, 9500000, 550000, 25, NAVY, True),
      T("Operators label sensitive volumes and public endpoints. Developers declare Service dependencies.", 1300000, 1970000, 9900000, 750000, 19, GRAY),
      T("2", 680000, 2920000, 550000, 550000, 28, TEAL, True), T("Build the data flow graph", 1300000, 2920000, 9500000, 550000, 25, NAVY, True),
      T("Volume mounts, Service selectors, and dependencies become directed edges.", 1300000, 3460000, 9900000, 600000, 19, GRAY),
      T("3", 680000, 4350000, 550000, 550000, 28, TEAL, True), T("Search and explain", 1300000, 4350000, 9500000, 550000, 25, NAVY, True),
      T("Breadth-first search finds a mismatched public endpoint and reports its shortest path.", 1300000, 4890000, 9900000, 700000, 19, GRAY)]
slides.append(slide(p))

p = base("Demo: safe portal passes, ads is denied", 4)
p += [T("Run live: make kind-demo", 700000, 1300000, 10600000, 520000, 24, BLUE, True),
      rect(700000, 2130000, 4700000, 1660000, PALE, radius=True),
      T("APPROVED", 900000, 2310000, 4300000, 380000, 18, TEAL, True),
      T("Public portal\npurpose: medical", 900000, 2750000, 4200000, 930000, 24, NAVY, True),
      rect(5700000, 2130000, 5800000, 1660000, "FBE8E9", radius=True),
      T("REJECTED: PURPOSE_MISMATCH", 5950000, 2310000, 5350000, 400000, 18, RED, True),
      T("Public ads\npurpose: advertising", 5950000, 2750000, 5200000, 930000, 24, NAVY, True),
      T("Path named in the rejection", 740000, 4130000, 10600000, 490000, 21, NAVY, True),
      T("patients PVC  →  db Deployment  →  db Service", 740000, 4680000, 10600000, 510000, 21, GRAY),
      T("→  backend Deployment  →  ads Service", 740000, 5200000, 10600000, 510000, 21, GRAY),
      T("medical ≠ advertising", 740000, 5810000, 6000000, 480000, 23, RED, True),
      rect(7600000, 5720000, 3900000, 610000, PALE, radius=True),
      T("VIEW REJECTION  ↗", 7850000, 5800000, 3400000, 450000, 18, NAVY, True, "ctr", link_slide=7)]
slides.append(slide(p))

p = base("Demo detail: the API server explains the denial", 7)
p += [T("Recorded Kind rejection, shortened for class", 700000, 1270000, 10900000, 510000, 23, BLUE, True),
      rect(690000, 1930000, 10800000, 3950000, NAVY, radius=True),
      T("PURPOSE_MISMATCH", 960000, 2170000, 10300000, 500000, 25, "F4979D", True),
      T("source: patients PVC  (medical)", 960000, 2760000, 10300000, 450000, 18, WHITE),
      T("endpoint: public ads Service  (advertising)", 960000, 3250000, 10300000, 450000, 18, WHITE),
      T("path: patients → db Deployment → db Service", 960000, 3850000, 10300000, 450000, 18, "C4E9E6"),
      T("      → backend Deployment → ads Service", 960000, 4340000, 10300000, 450000, 18, "C4E9E6"),
      T("fix: remove the path or ask an operator to approve medical purpose", 960000, 5050000, 10300000, 550000, 17, WHITE),
      T("← BACK TO DEMO", 750000, 6000000, 3300000, 450000, 18, BLUE, True, link_slide=4)]
slides.append(slide(p))

p = base("The webhook caught every counted live case", 5)
p += [T("34 / 34", 750000, 1560000, 4500000, 1100000, 49, TEAL, True), T("correct live decisions", 780000, 2740000, 4500000, 550000, 22, GRAY),
      T("76.5%", 6600000, 1560000, 4500000, 1100000, 49, BLUE, True), T("baseline accuracy", 6630000, 2740000, 4500000, 550000, 22, GRAY),
      rect(700000, 3730000, 10800000, 17000, PALE),
      T("13.4 ms", 750000, 4160000, 4500000, 1000000, 43, NAVY, True), T("added p95 at 100 Services", 780000, 5200000, 4500000, 550000, 21, GRAY),
      T("11 / 11", 6600000, 4160000, 4500000, 1000000, 43, NAVY, True), T("expected paths explained", 6630000, 5200000, 4500000, 550000, 21, GRAY),
      T("Source: real Kind cluster; 30-scenario corpus and dry-run latency campaign", 720000, 6040000, 10900000, 310000, 12, GRAY)]
slides.append(slide(p))

p = base("What the firewall cannot guarantee", 6)
p += [T("Declared paths can differ from real transfers", 720000, 1510000, 10600000, 620000, 27, NAVY, True),
      T("Undeclared traffic can evade the graph; a database path carrying only public data is denied.", 740000, 2250000, 10600000, 940000, 20, GRAY),
      rect(700000, 3550000, 10800000, 18000, PALE),
      T("Concurrent requests can share an old snapshot", 720000, 3890000, 10600000, 620000, 27, NAVY, True),
      T("Both changes passed in 39/40 default trials. Single-replica serialization: 0/40.", 740000, 4630000, 10600000, 940000, 20, GRAY),
      T("Takeaway: explainable admission checks for declared, transitive data flows.", 720000, 5730000, 10800000, 520000, 22, TEAL, True)]
slides.append(slide(p))
slides.append(slides.pop(4))  # Keep the detailed demo as an optional appendix.

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"

with ZipFile(OUT, "w", ZIP_DEFLATED) as z:
    z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/><Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/><Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/><Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>' + ''.join(f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>' for i in range(1, len(slides)+1)) + '</Types>')
    z.writestr("_rels/.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{R}/officeDocument" Target="ppt/presentation.xml"/></Relationships>')
    z.writestr("ppt/presentation.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentation xmlns:p="{P}" xmlns:r="{R}"><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:sldIdLst>' + ''.join(f'<p:sldId id="{255+i}" r:id="rId{i+1}"/>' for i in range(1,len(slides)+1)) + f'</p:sldIdLst><p:sldSz cx="{W}" cy="{H}" type="screen16x9"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>')
    z.writestr("ppt/_rels/presentation.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{R}/slideMaster" Target="slideMasters/slideMaster1.xml"/>' + ''.join(f'<Relationship Id="rId{i+1}" Type="{R}/slide" Target="slides/slide{i}.xml"/>' for i in range(1,len(slides)+1)) + '</Relationships>')
    z.writestr("ppt/slideMasters/slideMaster1.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldMaster xmlns:p="{P}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="{R}"><p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld><p:clrMap accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" bg1="lt1" bg2="lt2" folHlink="folHlink" hlink="hlink" tx1="dk1" tx2="dk2"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst></p:sldMaster>')
    z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{R}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/><Relationship Id="rId2" Type="{R}/theme" Target="../theme/theme1.xml"/></Relationships>')
    z.writestr("ppt/slideLayouts/slideLayout1.xml", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldLayout xmlns:p="{P}" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" type="blank" preserve="1"><p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')
    z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{R}/slideMaster" Target="../slideMasters/slideMaster1.xml"/></Relationships>')
    z.writestr("ppt/theme/theme1.xml", (ROOT / "scripts/presentation_theme.xml").read_bytes())
    for i, content in enumerate(slides, 1):
        z.writestr(f"ppt/slides/slide{i}.xml", content)
        jump_target = {4: 7, 7: 4}.get(i)
        jump = f'<Relationship Id="rId2" Type="{R}/slide" Target="slide{jump_target}.xml"/>' if jump_target else ''
        z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{R}/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>{jump}</Relationships>')

print(OUT)
