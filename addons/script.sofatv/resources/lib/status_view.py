"""Cached, human-readable recovery summaries. No network calls or stored secrets."""
import re


def clean_status(value, secrets=()):
    text=str(value or '').replace('\n',' ').replace('\r',' ')[:1200]
    for secret in sorted((str(v) for v in secrets if v is not None and len(str(v))>=4),key=len,reverse=True):
        text=text.replace(secret,'[private value hidden]')
    text=re.sub(r'(?i)\b(?:https?|ftp)://[^\s\]]+','[account address hidden]',text)
    text=re.sub(r'(?i)\b(?:auth|password|passwd|token|username)\s*[:=]\s*[^\s·]+','[private value hidden]',text)
    text=re.sub(r'(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?','[network address hidden]',text)
    return ''.join(c for c in text if c.isprintable())[:600]


def recovery_cards(meta,capacity,connections,network,cloud_connected,cloud_enabled,secrets=()):
    def status(key,default):return clean_status(meta.get(key) or default,secrets)
    channels=status('status','Choose your provider account to load channels.')
    guide=status('guide_status','Guide information has not been loaded yet.')
    playback=status('playback_status','Playback is stopped.')
    rules=status('rule_status','Recording rules check new guide information automatically.')
    cloud=status('cloud_status','Ready when this box is idle.' if cloud_connected else 'pCloud is not linked.')
    updates=status('update_status','Open Updates to check the signed release feed.')
    if not capacity.get('available'):
        drive=clean_status(capacity.get('message') or 'Choose or reconnect your USB recording drive.',secrets)
        drive+='[CR][CR]Recordings and live pause need the selected drive. Reconnect the same drive, or choose a folder on another attached drive. Existing files are not formatted or deleted.'
    else:
        drive='%.1f GiB free · approximately %.1f hours at %s Mb/s.'%(capacity['free_bytes']/1024**3,capacity['estimated_hours'],capacity.get('bitrate_mbps',10))
        if not capacity.get('usable_bytes'):drive='The recording drive is nearly full.[CR]'+drive
        elif not capacity.get('enough_for_pending',True):drive='Pending recordings may need more room than is available.[CR]'+drive
        drive+='[CR][CR]Allow room for padding and the live buffer. Estimates vary with channel bitrate. Choose Storage to review the drive and safe cleanup options.'
    network_text=('The Pi has a local network address. This is not an Internet or provider availability test.' if network else
                  'No local network address is available. Connect Ethernet or choose your Wi-Fi network.')
    network_text+='[CR][CR]This box is allocated %s provider connection%s. If the provider refuses another stream, stop playback on another device or review the shared subscription allowance. Recordings take priority when no spare connection remains.'%(int(connections),'' if int(connections)==1 else 's')
    cloud_text=('pCloud is linked. '+('Uploads are enabled.' if cloud_enabled else 'Uploads are paused.') if cloud_connected else
                'pCloud is not linked. Local recording still works; link the account if you want cloud copies.')
    cloud_text+='[CR][CR]'+cloud+'[CR][CR]Retry resumes eligible transfers when the box is idle. A network, account quota or sign-in problem may need attention first. Local video is kept until you explicitly remove it.'
    labels=['Back to SofaTV','Channels & guide · retry','Network connection','Recording drive · choose / reconnect',
            'pCloud · retry / setup','Software updates','Recording rules & upcoming','Export diagnostics','About this build']
    details=['Channels: '+channels+'[CR]Guide: '+guide+'[CR]Playback: '+playback+'[CR]Rules: '+rules+'[CR]pCloud: '+cloud+'[CR]Updates: '+updates,
             channels+'[CR][CR]Guide: '+guide+'[CR][CR]Retry reloads channels and guide in the background. Existing recording entries are kept. If it fails, check the network and your provider account.',
             network_text,drive,cloud_text,
             updates+'[CR][CR]Signed app updates can wait for idle time and a maintenance window. Playback, active or imminent recordings and cloud work defer installation. Open System updates for signed operating-system maintenance and rollback.',
             rules+'[CR][CR]Guide-based rules need provider schedule information. New-only rules also need usable episode data. Review Upcoming and Rules to see matches or change a timer.',
             'Save a local diagnostic report with account details removed. It includes bounded operational events and current status. Nothing is sent automatically.',
             'SofaTV 2.0 RC1[CR]Local status and recovery. Internet/provider checks run only when you choose a retry action.']
    return labels,details
