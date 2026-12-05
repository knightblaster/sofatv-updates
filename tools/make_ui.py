#!/usr/bin/env python3
"""Generate the lightweight native TV screens and local brand textures."""
from pathlib import Path
from xml.sax.saxutils import escape
import copy
import xml.etree.ElementTree as ET
from PIL import Image,ImageDraw,ImageFont
ROOT=Path(__file__).resolve().parents[1];ADDON=ROOT/'addons/script.sofatv'
MEDIA=ADDON/'resources/skins/Default/media';XML=ADDON/'resources/skins/Default/1080i'
MEDIA.mkdir(parents=True,exist_ok=True);XML.mkdir(parents=True,exist_ok=True)
for name,colour in {'background':'#101a20','panel':'#19262d','line':'#40535b','accent':'#d6ef91',
                    'selection':'#293e42','muted':'#233239','white':'#ffffff','black':'#000000','red':'#e18c7a'}.items():Image.new('RGB',(8,8),colour).save(MEDIA/(name+'.png'))

def image(x,y,w,h,texture,extra=''):
 return f'<control type="image"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><texture>{texture}.png</texture>{extra}</control>'
def label(ident,x,y,w,h,text,font='font27',colour='FFF2F0E9',extra=''):
 return f'<control type="label" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><font>{font}</font><textcolor>{colour}</textcolor><label>{escape(text)}</label>{extra}</control>'
def textbox(ident,x,y,w,h,text='',font='font27',colour='FFC1CDD0',extra=''):
 return f'<control type="textbox" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><font>{font}</font><textcolor>{colour}</textcolor><label>{escape(text)}</label>{extra}</control>'
def button(ident,x,y,w,text,left,right,down=100,up=None,height=62,font='font27',visible='',align='center',text_offset=14):
 up=down if up is None else up
 return f'''<control type="button" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>{height}</height>
 <label>{escape(text)}</label><font>{font}</font><textoffsetx>{text_offset}</textoffsetx><align>{align}</align><scroll>false</scroll>
 <textcolor>FFF2F0E9</textcolor><focusedcolor>FF101A20</focusedcolor><disabledcolor>FF7A909A</disabledcolor>
 <texturefocus border="0">accent.png</texturefocus><texturenofocus border="0">panel.png</texturenofocus>
 <onleft>{left}</onleft><onright>{right}</onright><ondown>{down}</ondown><onup>{up}</onup>{visible}</control>'''
def begin(default=200,background=True,dialog=False):
 return ['<?xml version="1.0" encoding="UTF-8"?><window'+(' type="dialog"' if dialog else '')+'><defaultcontrol always="true">'+str(default)+'</defaultcontrol><coordinates><system>1</system></coordinates><controls>']+([image(0,0,1920,1080,'background')] if background else [])
def header(title='YOUR CHANNELS. ONE REMOTE.'):
 return [label(1,72,42,400,65,'sofa[COLOR FFD6EF91]tv[/COLOR]','font60'),label(2,76,114,960,35,title,'font13','FFC1CDD0'),
 label(3,1560,50,280,55,'$INFO[System.Time]','font37',extra='<align>right</align>'),label(4,1190,114,650,35,'$INFO[System.Date]','font13','FFC1CDD0','<align>right</align>'),image(72,172,1776,2,'line')]
def save(name,controls):
 (XML/name).write_text('\n'.join(controls+['</controls></window>']),encoding='utf-8')
def list_control(ident,x,y,width,height,left,right,up,down,rowheight=96):
 titlewidth=width-180
 normal=f'''<control type="label"><left>18</left><top>5</top><width>{titlewidth}</width><height>48</height><font>font32</font><textcolor>FFF2F0E9</textcolor><label>$INFO[ListItem.Label]</label></control><control type="label"><left>20</left><top>54</top><width>{width-40}</width><height>33</height><font>font20_title</font><textcolor>FFC1CDD0</textcolor><label>$INFO[ListItem.Label2]</label></control>'''
 return f'''<control type="list" id="{ident}"><left>{x}</left><top>{y}</top><width>{width}</width><height>{height}</height><onleft>{left}</onleft><onright>{right}</onright><onup>{up}</onup><ondown>{down}</ondown><scrolltime>70</scrolltime>
 <itemlayout width="{width}" height="{rowheight}">{normal}</itemlayout><focusedlayout width="{width}" height="{rowheight}"><control type="image"><width>{width}</width><height>{rowheight-4}</height><texture>selection.png</texture></control><control type="image"><width>5</width><height>{rowheight-4}</height><texture>accent.png</texture><visible>Control.HasFocus({ident})</visible></control><control type="image"><width>{width}</width><height>3</height><texture>white.png</texture><visible>Control.HasFocus({ident}) + String.IsEqual(Window(Home).Property(sofatv.high_contrast),true)</visible></control>{normal}</focusedlayout></control>'''

# Home / live channel browser, with predictable visible actions.
x=begin()+header();x+=['<control type="group"><visible>!String.IsEqual(Window.Property(sofatv.setup),true)</visible>']
nav=[(412,72,180,'Home'),(401,268,180,'Live TV'),(403,464,180,'Guide'),(409,660,230,'Recordings'),(404,906,180,'Search'),(405,1658,190,'Settings')]
for i,(ident,left,width,title) in enumerate(nav):x.append(button(ident,left,201,width,title,nav[i-1][0],nav[(i+1)%len(nav)][0],200))
x+=[label(301,420,291,860,66,'Welcome home','font45'),label(302,423,361,850,40,'Pick up where you left off.','font20_title','FFC1CDD0'),label(6,76,312,300,35,'YOUR TELEVISION','font13','FFC1CDD0'),image(1318,312,2,555,'line')]
x.append('''<control type="list" id="200"><left>72</left><top>377</top><width>310</width><height>448</height><onleft>405</onleft><onright>100</onright><onup>412</onup><ondown>200</ondown><scrolltime>70</scrolltime><itemlayout width="310" height="64"><control type="label"><left>18</left><width>276</width><height>64</height><font>font27</font><label>$INFO[ListItem.Label]</label><textcolor>FFC1CDD0</textcolor></control></itemlayout><focusedlayout width="310" height="64"><control type="image"><width>310</width><height>60</height><texture>selection.png</texture></control><control type="image"><width>5</width><height>60</height><texture>accent.png</texture><visible>Control.HasFocus(200)</visible></control><control type="label"><left>18</left><width>276</width><height>64</height><font>font27</font><label>$INFO[ListItem.Label]</label><textcolor>FFF2F0E9</textcolor></control></focusedlayout></control>''')
# Native list virtualization only paints the visible rows.
x.append('''<control type="list" id="100"><left>420</left><top>422</top><width>850</width><height>416</height><onleft>200</onleft><onright>416</onright><onup>412</onup><ondown>415</ondown><scrolltime>70</scrolltime>''')
for focused in (False,True):
 tag='focusedlayout' if focused else 'itemlayout';x.append(f'<{tag} width="850" height="104">')
 if focused:x+=['<control type="image"><width>850</width><height>100</height><texture>selection.png</texture></control>','<control type="image"><width>5</width><height>100</height><texture>accent.png</texture><visible>Control.HasFocus(100)</visible></control>','<control type="image"><width>850</width><height>3</height><texture>white.png</texture><visible>Control.HasFocus(100) + String.IsEqual(Window(Home).Property(sofatv.high_contrast),true)</visible></control>']
 x+=['<control type="image"><left>16</left><top>16</top><width>78</width><height>64</height><aspectratio>keep</aspectratio><texture>$INFO[ListItem.Art(icon)]</texture><visible>!String.IsEmpty(ListItem.Art(icon))</visible></control>','<control type="label"><left>16</left><width>80</width><height>90</height><font>font27</font><textcolor>FFD6EF91</textcolor><label>$INFO[ListItem.Property(number)]</label><visible>String.IsEmpty(ListItem.Art(icon))</visible></control>','<control type="label"><left>108</left><top>8</top><width>665</width><height>46</height><font>font32</font><textcolor>FFF2F0E9</textcolor><label>$INFO[ListItem.Label]</label></control>','<control type="label"><left>110</left><top>57</top><width>655</width><height>35</height><font>font20_title</font><textcolor>FFC1CDD0</textcolor><label>$INFO[ListItem.Label2]</label></control>','<control type="label"><left>790</left><width>44</width><height>85</height><font>font27</font><textcolor>FFD6EF91</textcolor><label>$INFO[ListItem.Property(star)]</label></control>',f'</{tag}>']
x+=['</control>',textbox(309,436,452,810,350),label(303,1364,319,478,90,'Your next watch','font37'),textbox(304,1368,430,468,430)]
for args in [(415,420,180,'Watch',418,416),(416,612,180,'Details',415,417),(417,804,200,'Favourite',416,418),(418,1016,254,'Organize',417,415)]:
 ident,left,width,title,prev,nextid=args;x.append(button(ident,left,881,width,title,prev,nextid,100,height=58))
x+=['</control>','<control type="group"><visible>String.IsEqual(Window.Property(sofatv.setup),true)</visible>']
x+=[label(20,110,265,1000,150,'A little setup.[CR]Then, feet up.','font60'),textbox(21,116,455,990,150,'Scan the code with your phone.[CR]Enter your provider details once, then pick up the remote.','font32'),label(22,116,625,1050,55,'$INFO[Window(Home).Property(sofatv.address)]','font37','FFD6EF91'),label(23,116,698,1000,60,'Setup code: $INFO[Window(Home).Property(sofatv.code)]','font45'),textbox(24,116,780,980,70,'Phone and TV must use the same home network.[CR]No address? Choose Wi-Fi / network setup below.','font20_title'),image(1290,275,500,500,'white','<visible>!String.IsEmpty(Window(Home).Property(sofatv.qr))</visible>'),'<control type="image"><left>1306</left><top>291</top><width>468</width><height>468</height><aspectratio>keep</aspectratio><texture>$INFO[Window(Home).Property(sofatv.qr)]</texture><visible>!String.IsEmpty(Window(Home).Property(sofatv.qr))</visible></control>',textbox(26,1290,390,500,300,'Connect this box first.[CR][CR]Choose Wi-Fi / network setup, or plug in Ethernet.','font32',extra='<visible>String.IsEmpty(Window(Home).Property(sofatv.qr))</visible>'),label(25,1288,792,510,60,'Your sofa is waiting.','font32','FFC1CDD0','<align>center</align>'),button(411,116,872,380,'Wi-Fi / network setup',408,406,406),button(406,514,872,260,'New setup code',411,407,411),button(407,792,872,180,'Close',406,408,411,visible='<visible>String.IsEqual(Window(Home).Property(sofatv.configured),true)</visible>'),button(408,990,872,470,'Enter account with remote',407,411,411)]
x+=['</control>',image(72,967,1776,2,'line'),label(30,76,987,1120,40,'$INFO[Window(Home).Property(sofatv.status)]','font13','FFC1CDD0'),label(31,1210,987,630,40,'OK Select     Back Watch     Info Details','font13','FFC1CDD0','<align>right</align>')];save('SofaTV.xml',x)

# Three-hour guide with seven virtualized channel rows.
x=begin(3001)+header('PROGRAMME GUIDE · WATCH, RECORD, OR SAVE A RULE')
x+=[label(301,72,192,1000,56,'Programme guide','font37'),label(302,72,245,1500,33,'Arrows browse · OK for options','font20_title')]
for i in range(6):x.append(label(320+i,380+i*244,282,244,32,'','font20_title','FFC1CDD0'))
for row in range(7):
 x.append(button(400+row,72,316+row*74,290,'',1000+row*20,1000+row*20,400+(row+1)%7,400+(row-1)%7,height=70,font='font27',align='left',text_offset=76))
 x.append(label(450+row,84,320+row*74,58,64,'','font27','FFD6EF91'))
 x.append(label(470+row,136,316+row*74,218,70,'','font20_title','FFF2F0E9'))
 x.append('<control type="image" id="'+str(460+row)+'"><left>82</left><top>'+str(326+row*74)+'</top><width>58</width><height>48</height><aspectratio>keep</aspectratio><texture></texture></control>')
 for col in range(20):
  ident=1000+row*20+col;x.append(button(ident,380,316+row*74,140,'',ident,ident,ident,ident,height=70,font='font20_title',align='left'))
x+=['<control type="image" id="350"><left>380</left><top>300</top><width>2</width><height>532</height><texture>accent.png</texture></control>',label(303,72,850,1776,44,'','font32'),textbox(304,76,896,1772,58,'','font20_title')]
nav=[(3000,72,240,'← Earlier'),(3001,328,240,'Now'),(3002,584,240,'Later →'),(3010,840,260,'Jump to day'),(3011,1116,320,'Channel group'),(3020,1588,260,'Back')]
for i,(ident,left,width,title) in enumerate(nav):x.append(button(ident,left,976,width,title,nav[i-1][0],nav[(i+1)%len(nav)][0],1000,1000,height=58))
save('SofaTVGuide.xml',x)

# Dedicated recordings library, including cached cloud inventory.
x=begin(900)+header('YOUR RECORDINGS · READY WHEN YOU ARE')
tabs=[(700,72,208,'Recorded'),(701,296,208,'Upcoming'),(702,520,208,'Recording'),(703,744,208,'Failed'),(704,968,208,'pCloud'),(710,1308,250,'← Previous'),(711,1588,260,'Next →')]
for i,(ident,left,width,title) in enumerate(tabs):x.append(button(ident,left,201,width,title,tabs[i-1][0],tabs[(i+1)%len(tabs)][0],900,height=60))
x+=[label(301,72,282,1170,58,'Your recordings','font37'),label(302,76,342,1170,35,'','font20_title'),list_control(900,72,397,1198,456,605,600,700,600,rowheight=114),textbox(309,95,422,1135,360),image(1318,300,2,565,'line'),label(303,1364,316,478,100,'','font37'),textbox(304,1368,430,468,410)]
nav=[(600,72,230,'Options'),(601,318,230,'Storage'),(602,564,200,'Rules'),(603,780,200,'pCloud'),(604,996,180,'Search'),(606,1192,260,'Manual timer'),(605,1588,260,'Back')]
for i,(ident,left,width,title) in enumerate(nav):x.append(button(ident,left,925,width,title,nav[i-1][0],nav[(i+1)%len(nav)][0],900,900,height=64))
x+=[label(30,76,1010,1770,36,'Select a recording for playback, progress, keep and deletion options.','font20_title','FFC1CDD0')];save('SofaTVLibrary.xml',x)

# Programme details: direct actions, not nested long-press menus.
x=begin(510,background=False,dialog=True);x+=[image(0,0,1920,1080,'black','<colordiffuse>CCFFFFFF</colordiffuse>'),image(210,160,1500,760,'panel'),label(501,260,204,1400,80,'','font45'),label(502,264,298,1392,55,'','font27','FFD6EF91'),textbox(503,264,388,1388,300,'','font27'),'<control type="image" id="504"><left>1320</left><top>388</top><width>334</width><height>300</height><aspectratio>keep</aspectratio><texture></texture></control>']
nav=[(510,260,200,'Watch live'),(511,476,270,'Record'),(512,762,240,'Series rule'),(513,1018,300,'Team / keyword'),(514,1434,220,'Close')]
for i,(ident,left,width,title) in enumerate(nav):x.append(button(ident,left,750,width,title,nav[i-1][0],nav[(i+1)%len(nav)][0],ident,ident,height=70))
x+=[label(520,264,847,1380,34,'Recording rules use your provider’s guide. No guide? Use a manual timer.','font20_title','FFC1CDD0')];save('SofaTVDetails.xml',x)

# Video overlay keeps the picture visible and actions one click away.
x=begin(201,background=False,dialog=True);x+=[image(72,605,1776,425,'background'),image(72,605,1776,3,'accent'),label(301,102,625,1700,58,'','font37'),label(302,106,684,1692,50,'','font32'),textbox(303,106,740,1690,64,'','font20_title')]
buttons=[(201,'Pause / resume'),(202,'Go Live'),(203,'Record now'),(204,'Previous channel'),(205,'Audio'),(206,'Subtitles'),(209,'← Back 10 sec'),(210,'Forward 10 sec →'),(211,'Picture shape'),(207,'Channels'),(208,'Stop'),(212,'Close')]
for i,(ident,title) in enumerate(buttons):
 row=i//6;col=i%6
 x.append(button(ident,102+col*288,822+row*86,272,title,buttons[row*6+(col-1)%6][0],buttons[row*6+(col+1)%6][0],buttons[(i+6)%12][0],buttons[(i+6)%12][0],height=68,font='font27'))
save('SofaTVControls.xml',x)

# A real large-text font set uses Kodi's supported font selector.
fontfile=ROOT/'addons/skin.sofatv/xml/Font.xml';tree=ET.parse(fontfile);fonts=tree.getroot()
for child in list(fonts):
 if child.get('id')=='SofaLarge':fonts.remove(child)
base=next(f for f in fonts if f.get('id')=='Default');large=copy.deepcopy(base);large.set('id','SofaLarge');large.attrib.pop('idloc',None)
for font in large.findall('font'):
 size=font.find('size')
 if size is not None:
  original=float(size.text)
  if original<=37:size.text=str(round(original*1.15))
fonts.append(large);tree.write(fontfile,encoding='utf-8',xml_declaration=True)
fontpath='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
for name,size in [('icon.png',(512,512)),('fanart.png',(1920,1080))]:
 im=Image.new('RGB',size,'#101a20');draw=ImageDraw.Draw(im);font=ImageFont.truetype(fontpath,78 if size[0]==512 else 150)
 draw.text((size[0]*.12,size[1]*.38),'sofatv',font=font,fill='#d6ef91');im.save(ADDON/name)
print('Generated SofaTV home, guide, library, details and controls screens; large-text font set.')
