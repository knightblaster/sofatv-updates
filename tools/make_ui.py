#!/usr/bin/env python3
"""Generate Kodi XML and small local textures; run with Pillow installed."""
from pathlib import Path
from xml.sax.saxutils import escape
from PIL import Image, ImageDraw, ImageFont

ROOT=Path(__file__).resolve().parents[1]
ADDON=ROOT/'addons'/'script.sofatv'
MEDIA=ADDON/'resources'/'skins'/'Default'/'media'
MEDIA.mkdir(parents=True,exist_ok=True)

for name,colour in {'background':'#101a20','panel':'#19262d','line':'#304047',
                    'accent':'#d6ef91','selection':'#293e42','muted':'#233239','white':'#ffffff'}.items():
    Image.new('RGB',(8,8),colour).save(MEDIA/(name+'.png'))

def image(x,y,w,h,texture,extra=''):
    return f'<control type="image"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><texture>{texture}.png</texture>{extra}</control>'

def label(ident,x,y,w,h,text,font='font27',colour='FFF2F0E9',extra=''):
    return f'<control type="label" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><font>{font}</font><textcolor>{colour}</textcolor><label>{escape(text)}</label>{extra}</control>'

def button(ident,x,y,w,text,left,right,down=100,visible=''):
    return f'''<control type="button" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>62</height>
    <label>{escape(text)}</label><font>font27</font><textoffsetx>22</textoffsetx><align>center</align>
    <textcolor>FFF2F0E9</textcolor><focusedcolor>FF101A20</focusedcolor>
    <texturefocus border="0">accent.png</texturefocus><texturenofocus border="0">panel.png</texturenofocus>
    <onleft>{left}</onleft><onright>{right}</onright><ondown>{down}</ondown><onup>{down}</onup>{visible}</control>'''

def textbox(ident,x,y,w,h,text='',font='font27',colour='FFAFBDC0',extra=''):
    return f'<control type="textbox" id="{ident}"><left>{x}</left><top>{y}</top><width>{w}</width><height>{h}</height><font>{font}</font><textcolor>{colour}</textcolor><label>{escape(text)}</label>{extra}</control>'

xml=['''<?xml version="1.0" encoding="UTF-8"?><window>
<defaultcontrol always="true">200</defaultcontrol><coordinates><system>1</system></coordinates><controls>''']
xml+=[image(0,0,1920,1080,'background'),label(1,72,48,400,65,'sofa[COLOR FFD6EF91]tv[/COLOR]','font60'),
       label(2,76,121,600,35,'YOUR CHANNELS. ONE REMOTE.','font13','FFAFBDC0'),
       label(3,1560,56,280,55,'$INFO[System.Time]','font37','FFF2F0E9','<align>right</align>'),
       label(4,1190,119,650,35,'$INFO[System.Date]','font13','FFAFBDC0','<align>right</align>'),
       image(72,179,1776,2,'line')]
xml+=['<control type="group"><visible>!String.IsEqual(Window.Property(sofatv.setup),true)</visible>']
for args in [(401,72,207,188,'Live TV',405,402),(402,276,207,210,'Favourites',401,403),
             (403,502,207,160,'Guide',402,404),(404,678,207,180,'Search',403,409),
             (409,874,207,228,'Recordings',404,410),(410,1118,207,190,'Updates',409,405),
             (405,1658,207,190,'Settings',410,401)]:
    xml.append(button(*args))
xml+=[label(301,420,304,850,66,'Live TV','font45'),label(302,423,374,850,40,'Pick something good.','font20_title','FFAFBDC0'),
       label(6,76,325,300,35,'CHANNEL GROUPS','font13','FFAFBDC0'),
       image(1318,324,2,600,'line')]
xml.append('''<control type="list" id="200"><left>72</left><top>390</top><width>310</width><height>530</height>
 <onleft>405</onleft><onright>100</onright><onup>401</onup><ondown>200</ondown><pagecontrol>0</pagecontrol><scrolltime>80</scrolltime>
 <itemlayout width="310" height="64"><control type="label"><left>18</left><top>0</top><width>274</width><height>64</height><font>font27</font><label>$INFO[ListItem.Label]</label><textcolor>FFAFBDC0</textcolor></control></itemlayout>
 <focusedlayout width="310" height="64"><control type="image"><width>310</width><height>60</height><texture>selection.png</texture></control><control type="image"><width>5</width><height>60</height><texture>accent.png</texture><visible>Control.HasFocus(200)</visible></control><control type="label"><left>18</left><width>274</width><height>64</height><font>font27</font><label>$INFO[ListItem.Label]</label><textcolor>FFF2F0E9</textcolor></control></focusedlayout>
 </control>''')
xml.append('''<control type="list" id="100"><left>420</left><top>440</top><width>850</width><height>480</height>
 <onleft>200</onleft><onright>405</onright><onup>401</onup><ondown>100</ondown><scrolltime>80</scrolltime>
 <itemlayout width="850" height="96">
  <control type="label"><left>16</left><width>75</width><height>85</height><font>font27</font><textcolor>FFAFBDC0</textcolor><label>$INFO[ListItem.Property(number)]</label></control>
  <control type="label"><left>106</left><top>7</top><width>668</width><height>44</height><font>font32</font><textcolor>FFF2F0E9</textcolor><label>$INFO[ListItem.Label]</label></control>
  <control type="label"><left>108</left><top>50</top><width>650</width><height>32</height><font>font20_title</font><textcolor>FFAFBDC0</textcolor><label>$INFO[ListItem.Label2]</label></control>
  <control type="label"><left>785</left><width>50</width><height>80</height><font>font27</font><textcolor>FFD6EF91</textcolor><label>$INFO[ListItem.Property(star)]</label></control>
 </itemlayout>
 <focusedlayout width="850" height="96">
  <control type="image"><width>850</width><height>90</height><texture>selection.png</texture></control>
  <control type="image"><width>5</width><height>90</height><texture>accent.png</texture><visible>Control.HasFocus(100)</visible></control>
  <control type="label"><left>16</left><width>75</width><height>85</height><font>font27</font><textcolor>FFD6EF91</textcolor><label>$INFO[ListItem.Property(number)]</label></control>
  <control type="label"><left>106</left><top>7</top><width>668</width><height>44</height><font>font32</font><textcolor>FFF2F0E9</textcolor><label>$INFO[ListItem.Label]</label></control>
  <control type="label"><left>108</left><top>50</top><width>650</width><height>32</height><font>font20_title</font><textcolor>FFAFBDC0</textcolor><label>$INFO[ListItem.Label2]</label></control>
  <control type="label"><left>785</left><width>50</width><height>80</height><font>font27</font><textcolor>FFD6EF91</textcolor><label>$INFO[ListItem.Property(star)]</label></control>
 </focusedlayout></control>''')
xml+=[textbox(309,430,470,810,350),label(303,1364,332,478,90,'Your next watch','font37'),
       textbox(304,1368,454,468,430),label(9,1368,870,460,55,'OK to watch / choose programme','font27','FFD6EF91')]
xml+=['</control>','<control type="group"><visible>String.IsEqual(Window.Property(sofatv.setup),true)</visible>']
xml+=[label(20,110,265,1000,150,'A little setup.[CR]Then, feet up.','font60'),
       textbox(21,116,455,990,150,'Scan the code with your phone.[CR]Enter your provider details once, then pick up the remote.','font32'),
       label(22,116,625,1050,55,'$INFO[Window(Home).Property(sofatv.address)]','font37','FFD6EF91'),
       label(23,116,698,1000,60,'Setup code: $INFO[Window(Home).Property(sofatv.code)]','font45'),
       textbox(24,116,780,980,70,'Phone and TV must use the same home network.[CR]No address? Choose Wi-Fi / network setup below.','font20_title'),
       image(1290,275,500,500,'white','<visible>!String.IsEmpty(Window(Home).Property(sofatv.qr))</visible>'),
       '<control type="image"><left>1306</left><top>291</top><width>468</width><height>468</height><aspectratio>keep</aspectratio><texture>$INFO[Window(Home).Property(sofatv.qr)]</texture><visible>!String.IsEmpty(Window(Home).Property(sofatv.qr))</visible></control>',
       textbox(26,1290,390,500,300,'Connect this box first.[CR][CR]Choose Wi-Fi / network setup, or plug in Ethernet.','font32',extra='<visible>String.IsEmpty(Window(Home).Property(sofatv.qr))</visible>'),
       label(25,1288,792,510,60,'Your sofa is waiting.','font32','FFAFBDC0','<align>center</align>'),
       button(411,116,872,380,'Wi-Fi / network setup',408,406,406),
       button(406,514,872,260,'New setup code',411,407,411),
       button(407,792,872,180,'Close',406,408,411,'<visible>String.IsEqual(Window(Home).Property(sofatv.configured),true)</visible>'),
       button(408,990,872,470,'Enter account with remote',407,411,411)]
xml+=['</control>',image(72,967,1776,2,'line'),
      label(30,76,987,1120,40,'$INFO[Window(Home).Property(sofatv.status)]','font13','FFAFBDC0'),
      label(31,1210,987,630,40,'OK  Watch     Menu / long OK  Favourite','font13','FFAFBDC0','<align>right</align>'),
      '</controls></window>']
(ADDON/'resources'/'skins'/'Default'/'1080i'/'SofaTV.xml').write_text('\n'.join(xml),encoding='utf-8')

# Original, code-generated brand assets. No remote image requests or channel-logo dependencies.
fontfile='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
for name,size in [('icon.png',(512,512)),('fanart.png',(1920,1080))]:
    im=Image.new('RGB',size,'#101a20');draw=ImageDraw.Draw(im)
    font=ImageFont.truetype(fontfile,78 if size[0]==512 else 150)
    draw.text((size[0]*.12,size[1]*.38),'sofatv',font=font,fill='#d6ef91')
    im.save(ADDON/name)
print('Generated SofaTV XML and textures')
