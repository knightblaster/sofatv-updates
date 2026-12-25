"""Small native SofaTV dialogs; no network or provider operations on the UI thread."""
from pathlib import Path
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs
from .ui_window import ControlCache,MODALS,HomeReturn,home_action

ROOT=Path(xbmcvfs.translatePath(xbmcaddon.Addon().getAddonInfo('path')))


class Choices(ControlCache,xbmcgui.WindowXMLDialog):
    def __init__(self,*args,title,choices,details=None,preselect=0,description='',confirmation=False,**kwargs):
        super().__init__(*args,**kwargs)
        self.title=str(title);self.choices=[str(v) for v in choices];self.result=-1
        self.confirmation=confirmation;self.description=str(description or '');self.preselect=max(0,min(int(preselect),max(0,len(self.choices)-1)))
        self.details=[str(v) for v in details] if isinstance(details,(list,tuple)) else [str(details or '')]*len(self.choices)
    def onInit(self):
        self.clearControlCache()
        self.ready=True;self.window_id=xbmcgui.getCurrentWindowDialogId()
        self.setProperty('sofatv.confirmation','true' if self.confirmation else '')
        self.getControl(301).setLabel(self.title)
        self.getControl(302).setText(self.description)
        self.getControl(305).setLabel('Arrows choose · OK select · Back cancel')
        if self.confirmation:
            self.getControl(302).setHeight(360)
            self.getControl(900).setPosition(72,710);self.getControl(900).setHeight(200)
            self.getControl(303).setVisible(False);self.getControl(304).setVisible(False)
        items=[]
        for i,label in enumerate(self.choices):
            detail=self.details[i] if i<len(self.details) else ''
            item=xbmcgui.ListItem(label=label,label2=detail.replace('[CR]',' · ').replace('\n',' · '))
            items.append(item)
        control=self.getControl(900);self.setListItems(900,items)
        if items:self.selectListItem(900,self.preselect);self.setFocusId(900)
        else:self.setFocusId(901)
        self.update_details()
        MODALS.initialized(self)
    def update_details(self):
        if not getattr(self,'ready',False):return
        position=self.paintPositions({900:len(self.choices)}).get(900,-1)
        self.getControl(303).setText(self.choices[position] if 0<=position<len(self.choices) else 'Nothing to choose')
        self.getControl(304).setText(self.details[position] if 0<=position<len(self.details) else self.description)
    def onFocus(self,ident):
        if not getattr(self,'ready',False):return
        if ident==900:self.update_details()
    @home_action
    def onAction(self,action):
        if not getattr(self,'ready',False):return
        if action.getId() in (10,92):self.close()
        else:self.update_details()
    @home_action
    def onClick(self,ident):
        if not getattr(self,'ready',False):return
        if ident==900:
            position=self.selectedPosition(900,focus=900)
            if 0<=position<len(self.choices):self.result=position;self.close()
        elif ident==901:self.close()
    def close(self):
        if getattr(self,'_closing',False):return
        self._closing=True;self.ready=False;super().close()
    def cancel_for_home(self):self.home_cancelled=True;self.result=-1;self.close()


def choose(title,choices,details=None,preselect=0,description=''):
    if not choices:return -1
    if MODALS.pending is not None:raise HomeReturn()
    window=Choices('SofaTVMenu.xml',str(ROOT),'Default','1080i',title=title,choices=choices,details=details,preselect=preselect,description=description)
    token=MODALS.enter(window)
    try:
        window.doModal()
        if getattr(window,'home_cancelled',False):raise HomeReturn()
        return window.result
    finally:
        window.ready=False
        del window
        MODALS.leave(token)


select=choose


def confirm(title,message,yes_label='Confirm',no_label='Cancel'):
    """A destructive action is never the initially selected choice."""
    if MODALS.pending is not None:raise HomeReturn()
    window=Choices('SofaTVMenu.xml',str(ROOT),'Default','1080i',title=title,choices=[no_label,yes_label],description=str(message),confirmation=True)
    token=MODALS.enter(window)
    try:
        window.doModal()
        if getattr(window,'home_cancelled',False):raise HomeReturn()
        return window.result==1
    finally:
        window.ready=False
        del window
        MODALS.leave(token)
