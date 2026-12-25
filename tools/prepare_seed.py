from pathlib import Path
import shutil,sqlite3,xml.etree.ElementTree as E
from fetch_inputstream import verify_installation
root=Path(__file__).resolve().parents[1]
# Fail before changing any seed files if the replay dependency is absent or altered.
verify_installation(root/'addons')
base=root/'addons/skin.sofatv'
skin=root/'addons/skin.sofatv'
if base.resolve()!=skin.resolve():
 shutil.copytree(base,skin,dirs_exist_ok=True)
for p in skin.rglob('*.xml'):
 p.write_text(p.read_text().replace('skin.estuary','skin.sofatv'),encoding='utf-8')
p=skin/'addon.xml'
r=E.parse(p);r.getroot().set('name','SofaTV Shell');r.getroot().set('version','1.99.1');r.getroot().set('provider-name','SofaTV; Estuary by phil65 and Ichabod Fletchman')
r.write(p,encoding='utf-8',xml_declaration=True)
(skin/'xml/Home.xml').write_text('''<?xml version="1.0" encoding="UTF-8"?><window>
<defaultcontrol>10</defaultcontrol><onload>RunScript(script.sofatv)</onload><controls>
<control type="image"><width>1920</width><height>1080</height><texture>special://home/addons/script.sofatv/fanart.png</texture></control>
<control type="button" id="10"><left>200</left><top>720</top><width>450</width><height>90</height><label>Open SofaTV</label><font>font37</font><onclick>RunScript(script.sofatv)</onclick><ondown>11</ondown><texturefocus colordiffuse="FFD6EF91">colors/white.png</texturefocus><texturenofocus colordiffuse="FF293E42">colors/white.png</texturenofocus><focusedcolor>FF101A20</focusedcolor></control>
<control type="button" id="11"><left>200</left><top>830</top><width>450</width><height>90</height><label>System settings</label><font>font37</font><onclick>ActivateWindow(settings)</onclick><onup>10</onup><texturefocus colordiffuse="FFD6EF91">colors/white.png</texturefocus><texturenofocus colordiffuse="FF293E42">colors/white.png</texturenofocus><focusedcolor>FF101A20</focusedcolor></control>
</controls></window>''',encoding='utf-8')
seed=root/'image-seed'
user=seed/'.kodi/userdata';user.mkdir(parents=True,exist_ok=True)
(user/'keymaps').mkdir(exist_ok=True)
settings={'lookandfeel.skin':'skin.sofatv','lookandfeel.font':'Default','locale.timezonecountry':'Philippines','locale.timezone':'Asia/Manila','videoplayer.adjustrefreshrate':'0','audiooutput.passthrough':'false','audiooutput.channels':'1','services.webserver':'false','services.airplay':'false','services.upnpserver':'false','services.upnprenderer':'false','services.esenabled':'false','debug.showloginfo':'false','powermanagement.displaysoff':'0','powermanagement.shutdowntime':'0','screensaver.mode':'screensaver.xbmc.builtin.dim','screensaver.time':'5','videoscreen.screenmode':'0192001080060.00000pstd'}
r=E.Element('settings',version='2')
for k,v in settings.items():E.SubElement(r,'setting',id=k).text=v
E.SubElement(r,'resolutions')
E.SubElement(r,'viewstates')
E.indent(r);E.ElementTree(r).write(user/'guisettings.xml',encoding='utf-8',xml_declaration=True)
(user/'advancedsettings.xml').write_text('''<advancedsettings><loglevel hide="true">-1</loglevel><splash>false</splash></advancedsettings>''')
# Keep detailed Kodi logging off: stream URLs can contain provider credentials.
key=E.Element('keymap');glob=E.SubElement(key,'global')
for device,keys in [('keyboard',{'home':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})','f1':'RunScript(script.sofatv)'}),('remote',{'guide':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"guide"})','livetv':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})'})]:
 d=E.SubElement(glob,device)
 for k,v in keys.items():E.SubElement(d,k).text=v
full=E.SubElement(key,'FullscreenVideo')
for device,keys in [('keyboard',{'pageup':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"next"})','pagedown':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"previous"})','x':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"stop"})','escape':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})','backspace':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})','left':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"rewind"})','right':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"forward"})','return':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"controls"})','enter':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"controls"})','space':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"pause"})'}),('remote',{'channelplus':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"next"})','channelminus':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"previous"})','back':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})','stop':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"stop"})','guide':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"guide"})','left':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"rewind"})','right':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"forward"})','select':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"controls"})','info':'NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"controls"})','pause':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"pause"})','record':'NotifyAll(SofaTV,SofaTV.Remote,{"command":"record"})'})]:
 d=E.SubElement(full,device)
 for k,v in keys.items():E.SubElement(d,k).text=v
E.indent(key);E.ElementTree(key).write(user/'keymaps/sofatv.xml',encoding='utf-8',xml_declaration=True)
le=user/'addon_data/service.libreelec.settings';le.mkdir(parents=True,exist_ok=True)
(le/'oe_settings.xml').write_text('''<?xml version="1.0"?><libreelec><addon_config/><settings><libreelec><wizard_completed>True</wizard_completed></libreelec><system><hostname>SofaTV</hostname></system><updates><AutoUpdate>manual</AutoUpdate></updates><services><ssh>0</ssh><samba>0</samba></services></settings></libreelec>''')
(user/'Database').mkdir(exist_ok=True)
dbpath=user/'Database/Addons33.db'
if dbpath.exists():dbpath.unlink()
db=sqlite3.connect(dbpath)
db.executescript('''
CREATE TABLE version(idVersion INTEGER, iCompressCount INTEGER);
INSERT INTO version VALUES(33,0);
CREATE TABLE addons(id INTEGER PRIMARY KEY,metadata BLOB,addonID TEXT NOT NULL,version TEXT NOT NULL,name TEXT NOT NULL,summary TEXT NOT NULL,news TEXT NOT NULL,description TEXT NOT NULL);
CREATE TABLE repo(id INTEGER PRIMARY KEY,addonID TEXT,checksum TEXT,lastcheck TEXT,version TEXT,nextcheck TEXT);
CREATE TABLE addonlinkrepo(idRepo INTEGER,idAddon INTEGER);
CREATE TABLE update_rules(id INTEGER PRIMARY KEY,addonID TEXT,updateRule INTEGER);
CREATE TABLE package(id INTEGER PRIMARY KEY,addonID TEXT,filename TEXT,hash TEXT);
CREATE TABLE installed(id INTEGER PRIMARY KEY,addonID TEXT UNIQUE,enabled BOOLEAN,installDate TEXT,lastUpdated TEXT,lastUsed TEXT,origin TEXT NOT NULL DEFAULT '',disabledReason INTEGER NOT NULL DEFAULT 0);
CREATE INDEX idxAddons ON addons(addonID);
CREATE UNIQUE INDEX ix_addonlinkrepo_1 ON addonlinkrepo(idAddon,idRepo);
CREATE UNIQUE INDEX ix_addonlinkrepo_2 ON addonlinkrepo(idRepo,idAddon);
CREATE UNIQUE INDEX idxUpdate_rules ON update_rules(addonID,updateRule);
CREATE UNIQUE INDEX idxPackage ON package(filename);
INSERT INTO installed(addonID,enabled,installDate) VALUES('script.sofatv',1,'2026-12-05 00:00:00');
INSERT INTO installed(addonID,enabled,installDate) VALUES('skin.sofatv',1,'2026-12-05 00:00:00');
INSERT INTO installed(addonID,enabled,installDate) VALUES('tools.ffmpeg-tools',1,'2026-12-05 00:00:00');
INSERT INTO installed(addonID,enabled,installDate) VALUES('inputstream.adaptive',1,'2026-12-08 00:00:00');
''');db.commit();db.close()
for binary in (root/'addons/tools.ffmpeg-tools/bin').iterdir():
 binary.chmod(0o755)
for addon in root.joinpath('addons').iterdir():
 shutil.copytree(addon,seed/'.kodi/addons'/addon.name,dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
print('Prepared image seed',seed)

helper=seed/'.config/sofatv';helper.mkdir(parents=True,exist_ok=True)
shutil.copytree(root/'licenses/inputstream.adaptive',helper/'licenses/inputstream.adaptive',dirs_exist_ok=True)
shutil.copy2(root/'tools/ota_bootstrap.py',helper/'ota_bootstrap.py')
shutil.copy2(root/'addons/script.sofatv/resources/lib/ota.py',helper/'ota.py')
shutil.copy2(root/'tools/trusted-update.pem',helper/'trusted-update.pem')
for filename in ('system_ota.py','fat_image.py'):
 shutil.copy2(root/'tools'/filename,helper/filename)
(helper/'system-version.json').write_text('{"version":"1.99.1","slot":2}\n')
system=seed/'.config/system.d';system.mkdir(parents=True,exist_ok=True)
(system/'sofatv-system-health.service').write_text('''[Unit]
Description=SofaTV system update health and rollback
After=kodi.service
Wants=kodi.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /storage/.config/sofatv/system_ota.py health
TimeoutStartSec=300
[Install]
WantedBy=kodi.target
''')
(system/'multi-user.target.wants/sofatv-system-health.service').unlink(missing_ok=True)
want=system/'kodi.target.wants';want.mkdir(exist_ok=True)
link=want/'sofatv-system-health.service'
if not link.exists():link.symlink_to('../sofatv-system-health.service')
drop=seed/'.config/system.d/kodi.service.d';drop.mkdir(parents=True,exist_ok=True)
(drop/'sofatv-ota.conf').write_text('[Service]\nExecStartPre=/usr/bin/python3 /storage/.config/sofatv/ota_bootstrap.py preflight\nExecStartPost=/usr/bin/python3 /storage/.config/sofatv/ota_bootstrap.py health\nTimeoutStartSec=180\n')
# Keep LibreELEC's platform allocator policy. Remove only our experimental
# build-seed override so reusing a local seed cannot carry it into an image.
(drop/'sofatv-memory.conf').unlink(missing_ok=True)

(helper/'update-source.json').write_text('{"repository":"knightblaster/sofatv-updates","channel":"beta"}\n')
