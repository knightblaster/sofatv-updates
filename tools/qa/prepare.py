#!/usr/bin/env python3
"""Prepare explicitly isolated portable Kodi storage. Never creates a Pi image."""
from pathlib import Path
import argparse,json,os,shutil,sqlite3,sys,xml.etree.ElementTree as ET
if __package__ in (None,''):sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from tools.qa.bridge import atomic,PURPOSE
from tools.qa.fixtures import seed,SCENARIOS
SOURCE=Path(__file__).resolve().parents[2]


def check_runtime(path):
    path=Path(path).resolve()
    if path.name!='portable_data' or path==Path.home()/'.kodi' or path==Path('/storage'):
        raise ValueError('Only an explicitly isolated directory named portable_data is accepted.')
    if 'image-seed' in path.parts or path.is_relative_to(SOURCE):
        raise ValueError('QA storage must remain outside reusable release source/image seeds.')
    profile=path/'userdata/addon_data/script.sofatv'
    if (profile/'pcloud.json').exists():raise ValueError('Refusing a pCloud-linked profile.')
    if (profile/'provider.json').exists() and not (profile/'.sofatv-qa-profile').exists():
        raise ValueError('Refusing to overwrite an existing unmarked provider account.')
    return path


def prepare(runtime,work,scenario='standard',desktop_gui=None,theme='normal',**fixture_options):
    if theme not in ('normal','large','contrast','large-contrast'):raise ValueError('Unknown QA theme.')
    runtime=check_runtime(runtime);work=Path(work).resolve()
    if work.is_relative_to(SOURCE):raise ValueError('QA work/output must remain outside release source.')
    runtime.mkdir(parents=True,exist_ok=True,mode=0o700);work.mkdir(parents=True,exist_ok=True,mode=0o700)
    runtime.chmod(0o700);work.chmod(0o700)
    atomic(work/'.sofatv-qa-work.json',{'purpose':PURPOSE,'format':1,'runtime':str(runtime)})
    for addon in ('script.sofatv','skin.sofatv'):
        target=runtime/'addons'/addon
        shutil.rmtree(target,ignore_errors=True)
        shutil.copytree(SOURCE/'addons'/addon,target,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    if desktop_gui:
        if desktop_gui!='5.16':raise ValueError('The only desktop test override supported is 5.16.')
        p=runtime/'addons/skin.sofatv/addon.xml';tree=ET.parse(p)
        tree.find("./requires/import[@addon='xbmc.gui']").set('version',desktop_gui)
        tree.write(p,encoding='utf-8',xml_declaration=True)
    qa=runtime/'addons/service.sofatv.qa';qa.mkdir(exist_ok=True)
    (qa/'addon.xml').write_text('''<addon id="service.sofatv.qa" version="1.0.0" name="SofaTV isolated QA bridge" provider-name="SofaTV tests"><requires><import addon="xbmc.python" version="3.0.0"/></requires><extension point="xbmc.service" library="service.py" start="startup"/><extension point="xbmc.addon.metadata"><summary lang="en_GB">Test only; excluded from app and image releases.</summary><platform>all</platform></extension></addon>''')
    shutil.copyfile(Path(__file__).with_name('bridge_service.py'),qa/'service.py')
    user=runtime/'userdata';(user/'Database').mkdir(parents=True,exist_ok=True)
    profile=user/'addon_data/script.sofatv';profile.mkdir(parents=True,exist_ok=True,mode=0o700)
    (profile/'.sofatv-qa-profile').write_text('Synthetic UI QA profile; never release.\n')
    db=sqlite3.connect(user/'Database/Addons33.db')
    db.executescript('''CREATE TABLE IF NOT EXISTS version(idVersion INTEGER,iCompressCount INTEGER);
      CREATE TABLE IF NOT EXISTS addons(id INTEGER PRIMARY KEY,metadata BLOB,addonID TEXT NOT NULL,version TEXT NOT NULL,name TEXT NOT NULL,summary TEXT NOT NULL,news TEXT NOT NULL,description TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS repo(id INTEGER PRIMARY KEY,addonID TEXT,checksum TEXT,lastcheck TEXT,version TEXT,nextcheck TEXT);
      CREATE TABLE IF NOT EXISTS addonlinkrepo(idRepo INTEGER,idAddon INTEGER);
      CREATE TABLE IF NOT EXISTS update_rules(id INTEGER PRIMARY KEY,addonID TEXT,updateRule INTEGER);
      CREATE TABLE IF NOT EXISTS package(id INTEGER PRIMARY KEY,addonID TEXT,filename TEXT,hash TEXT);
      CREATE TABLE IF NOT EXISTS installed(id INTEGER PRIMARY KEY,addonID TEXT UNIQUE,enabled BOOLEAN,installDate TEXT,lastUpdated TEXT,lastUsed TEXT,origin TEXT NOT NULL DEFAULT '',disabledReason INTEGER NOT NULL DEFAULT 0);''')
    if not db.execute('SELECT 1 FROM version').fetchone():db.execute('INSERT INTO version VALUES(33,0)')
    for addon in ('script.sofatv','skin.sofatv','service.sofatv.qa'):
        db.execute("INSERT INTO installed(addonID,enabled,installDate) VALUES(?,1,'2026-12-05 00:00:00') ON CONFLICT(addonID) DO UPDATE SET enabled=1",(addon,))
    db.commit();db.close()
    settings={'lookandfeel.skin':'skin.sofatv','lookandfeel.font':'SofaLarge' if theme in ('large','large-contrast') else 'Default','locale.timezonecountry':'Philippines','locale.timezone':'Asia/Manila',
      'services.webserver':'false','services.esenabled':'false','debug.showloginfo':'false','screensaver.mode':'','audiooutput.passthrough':'false','lookandfeel.soundskin':''}
    tree=ET.Element('settings',version='2')
    # Kodi persists application mute/volume under the audio node. QA only.
    ET.SubElement(tree,'resolutions');ET.SubElement(tree,'viewstates')
    audio=ET.SubElement(tree,'audio');ET.SubElement(audio,'mute').text='true';ET.SubElement(audio,'fvolumelevel').text='0.000000'
    for key,value in settings.items():ET.SubElement(tree,'setting',id=key).text=value
    ET.ElementTree(tree).write(user/'guisettings.xml',encoding='utf-8',xml_declaration=True)
    (user/'advancedsettings.xml').write_text('<advancedsettings><loglevel hide="true">-1</loglevel><splash>false</splash></advancedsettings>')
    # These mappings exercise SofaTV's essential keys without dedicated coloured buttons.
    (user/'keymaps').mkdir(exist_ok=True)
    (user/'keymaps/sofatv-qa.xml').write_text('''<keymap><global><keyboard><home>NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})</home></keyboard></global><FullscreenVideo><keyboard><backspace>NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})</backspace><escape>NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"home"})</escape><return>NotifyAll(SofaTV,SofaTV.RemoteUI,{"command":"controls"})</return><left>NotifyAll(SofaTV,SofaTV.Remote,{"command":"rewind"})</left><right>NotifyAll(SofaTV,SofaTV.Remote,{"command":"forward"})</right><space>NotifyAll(SofaTV,SofaTV.Remote,{"command":"pause"})</space></keyboard></FullscreenVideo></keymap>''')
    helper=work/'helper';helper.mkdir(exist_ok=True)
    for name,source in (('ota.py',SOURCE/'addons/script.sofatv/resources/lib/ota.py'),('ota_bootstrap.py',SOURCE/'tools/ota_bootstrap.py'),('trusted-update.pem',SOURCE/'tools/trusted-update.pem')):
        shutil.copyfile(source,helper/name)
    atomic(helper/'update-source.json',{'repository':''})
    result=seed(profile,work,scenario=scenario,**fixture_options)
    from resources.lib.experience import Experience
    from resources.lib.core import Store
    experience=Experience(Store(profile))
    prefs=experience.prefs()
    prefs.update(large_text=theme in ('large','large-contrast'),high_contrast=theme in ('contrast','large-contrast'))
    experience.set_prefs(**prefs)
    atomic(profile/'experience.json',prefs)
    result.update(runtime=str(runtime),helper=str(helper),qa_work=str(work),desktop_gui_override=desktop_gui,release_source_modified=False,cold_start_theme=theme)
    atomic(work/'prepare-result.json',result)
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--runtime',required=True);p.add_argument('--work',required=True)
    p.add_argument('--scenario',choices=SCENARIOS,default='standard');p.add_argument('--desktop-gui',choices=('5.16',))
    p.add_argument('--theme',choices=('normal','large','contrast','large-contrast'),default='normal')
    p.add_argument('--channels',type=int,default=12);p.add_argument('--epg-channels',type=int,default=48);p.add_argument('--days',type=int,default=1)
    p.add_argument('--recordings',type=int,default=8);p.add_argument('--at',type=int);p.add_argument('--port',type=int,default=18776);p.add_argument('--media')
    args=vars(p.parse_args());print(json.dumps(prepare(**args),indent=2))
