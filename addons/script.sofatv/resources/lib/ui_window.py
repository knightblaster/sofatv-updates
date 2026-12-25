"""Keep one Python binding wrapper per static control for a window lifetime."""
import time


class HomeReturn(Exception):
    """Cancel an entire owned action, rather than one nested picker step."""


def home_action(callback):
    def run(*args,**kwargs):
        owner=args[0] if args else None
        enter=getattr(owner,'_enter_home_action',None);leave=getattr(owner,'_leave_home_action',None)
        if enter:enter()
        failed=False
        try:
            try:return callback(*args,**kwargs)
            except HomeReturn:return None
            except BaseException:failed=True;raise
        finally:
            if leave:leave(failed)
    run.__name__=callback.__name__
    return run


class ModalRegistry:
    """Own child-window lifetimes and defer Home until their frames unwind."""
    def __init__(self):self.stack=[];self.pending=None;self.closing=False;self.home_epoch=0;self.opening_home=None;self.identified=set()
    def enter(self,window):
        if self.pending is not None:raise HomeReturn()
        if len(self.stack)>=16:raise RuntimeError('Too many SofaTV child screens')
        token=object();self.stack.append((token,window))
        if getattr(window,'window_id',None) is not None:self.identified.add(token)
        return token
    def leave(self,token):
        if self.opening_home and self.opening_home['token'] is token:self.opening_home=None
        self.identified.discard(token)
        self.stack=[entry for entry in self.stack if entry[0] is not token]
        self.complete()
    def owns(self,window_id):
        return any(token in self.identified and getattr(window,'window_id',None)==window_id for token,window in self.stack)
    def defer_opening_home(self,owner,native_id,callback,now=None):
        """Wait for one registered frame to prove an observed custom native ID.

        An opening frame is not yet ownership. This method never closes a
        window; initialized() must confirm the exact frame and ID first.
        """
        if type(native_id) is not int or not 13000<=native_id<=13099 or not self.stack:return False
        token,window=self.stack[-1]
        if token in self.identified or getattr(window,'_closing',False) or getattr(window,'window_id',None) not in (None,native_id):return False
        now=time.monotonic_ns() if now is None else now
        old=self.opening_home
        if old and old['token'] is token and old['owner']==owner and old['native_id']==native_id and 0<=now-old['received_ns']<=5_000_000_000:return True
        self.opening_home={'owner':owner,'token':token,'native_id':native_id,'callback':callback,'received_ns':now}
        return True
    def initialized(self,window,now=None):
        """Called last in owned onInit; no native control work may follow it."""
        token=next((token for token,item in self.stack if item is window),None)
        if token is None:return False
        if getattr(window,'ready',False) and not getattr(window,'_closing',False) and getattr(window,'window_id',None) is not None:self.identified.add(token)
        pending=self.opening_home
        if pending is None or token is not pending['token']:return False
        self.opening_home=None
        now=time.monotonic_ns() if now is None else now
        if not 0<=now-pending['received_ns']<=5_000_000_000:return False
        if not getattr(window,'ready',False) or getattr(window,'_closing',False) or getattr(window,'window_id',None)!=pending['native_id']:return False
        return bool(pending['callback'](pending['owner']))
    def return_home(self,owner,callback,can_complete):
        self.opening_home=None
        self.home_epoch+=1
        self.pending=(owner,callback,can_complete);self.closing=True
        try:
            for _,window in reversed(self.stack):
                cancel=getattr(window,'cancel_for_home',None)
                if cancel:cancel()
                else:window.close()
        finally:self.closing=False
        self.complete()
    def cancel(self,owner):
        if self.opening_home and self.opening_home['owner']==owner:self.opening_home=None
        if self.pending and self.pending[0]==owner:self.pending=None
    def complete(self):
        if self.stack or self.closing or self.pending is None:return
        owner,callback,can_complete=self.pending
        if not can_complete():return
        self.pending=None;callback()


MODALS=ModalRegistry()


class ControlCache:
    __slots__=()

    def clearControlCache(self):
        """Start a fresh native-control epoch whenever Kodi initialises XML."""
        self._sofatv_controls={}
        self._sofatv_selection_owner=str(time.monotonic_ns())
        self._sofatv_selection_serial=0;self._sofatv_selection_models={}
        if not hasattr(self,'_sofatv_selection_paint'):self._sofatv_selection_paint={}
        if hasattr(self,'setProperty'):self.setProperty('sofatv.selection_owner',self._sofatv_selection_owner)

    def getControl(self,control_id):
        controls=getattr(self,'_sofatv_controls',None)
        if controls is None:
            controls={};self._sofatv_controls=controls
        if control_id not in controls:
            # A failed native lookup never enters the cache. Do not change
            # binding reference counts; the owning window owns this dictionary.
            controls[control_id]=super().getControl(control_id)
        return controls[control_id]

    def _selectionScope(self):
        # Python-owned scalars only: no native binding getter may enter here.
        return (getattr(self,'_sofatv_selection_owner',''),getattr(self,'_sofatv_selection_serial',0),
            getattr(self,'generation',None),getattr(self,'window_id',None),MODALS.home_epoch,
            bool(getattr(self,'ready',False)),bool(getattr(self,'_closing',False)),
            bool(getattr(self,'returning_home',False)),bool(getattr(self,'home_cancelled',False)),
            bool(getattr(self,'_initializing',False)),getattr(self,'view',None),
            getattr(self,'dashboard_focus',None),MODALS.pending is not None,
            bool(MODALS.stack and MODALS.stack[-1][1] is not self))

    def setListItems(self,control_id,items):
        # One scalar per static list; a shared item tag proves queued native
        # LABEL_BIND has reached this model, including equal-size replacements.
        serial=getattr(self,'_sofatv_selection_serial',0)+1;self._sofatv_selection_serial=serial
        owner=getattr(self,'_sofatv_selection_owner','')
        tag=owner+':'+str(serial)+':'+str(control_id)
        for item in items:item.setProperty('sofatv.selection_model',tag)
        models=getattr(self,'_sofatv_selection_models',None)
        if models is None:self._sofatv_selection_models={};models=self._sofatv_selection_models
        models[control_id]=(serial,len(items),tag)
        if not hasattr(self,'_sofatv_selection_paint'):self._sofatv_selection_paint={}
        self._sofatv_selection_paint.pop(control_id,None)
        if items:self._rememberSelection(control_id,0)
        control=self.getControl(control_id);control.reset();control.addItems(items)

    def selectedPositions(self,control_ids,focus=None):
        # The module entry point installs its language hook; never call the
        # demonstrated bound ControlList.getSelectedPosition graphics-lock path.
        ids=tuple(control_ids);empty={ident:-1 for ident in ids}
        if not ids or len(ids)>16 or any(type(ident) is not int or not 1<=ident<=9999 for ident in ids):return empty
        before=self._selectionScope();models=getattr(self,'_sofatv_selection_models',{})
        expected={ident:models.get(ident) for ident in ids}
        if not before[0] or not before[5] or any(before[index] for index in (6,7,8,9,12,13)):return empty
        bound={ident:value for ident,value in expected.items() if value and value[1]>0}
        if not bound:return empty
        import json
        import xbmc
        owner_label='Window.Property(sofatv.selection_owner)';focus_label='System.CurrentControlId'
        labels=[owner_label,focus_label]
        for ident in bound:
            prefix='Container('+str(ident)+')'
            labels.extend([prefix+'.CurrentItem',prefix+'.NumAllItems',prefix+'.ListItem.Property(sofatv.selection_model)'])
        try:
            raw=xbmc.executeJSONRPC(json.dumps({'jsonrpc':'2.0','id':1,'method':'XBMC.GetInfoLabels','params':{'labels':labels}},separators=(',',':')))
            if not isinstance(raw,str) or len(raw)>32768:return empty
            envelope=json.loads(raw)
            if not isinstance(envelope,dict):return empty
            result=envelope.get('result')
            if envelope.get('jsonrpc')!='2.0' or type(envelope.get('id')) is not int or envelope['id']!=1 or 'error' in envelope or not isinstance(result,dict):return empty
            if self._selectionScope()!=before or any(getattr(self,'_sofatv_selection_models',{}).get(ident)!=value for ident,value in expected.items()):return empty
            if result.get(owner_label)!=before[0]:return empty
            native_focus=result.get(focus_label,'')
            if not isinstance(native_focus,str) or not native_focus.isascii() or not native_focus.isdecimal() or not 1<=int(native_focus)<=9999:return empty
            if focus is not None and int(native_focus) not in ((focus,) if type(focus) is int else focus):return empty
            for ident,value in bound.items():
                prefix='Container('+str(ident)+')';current=result.get(prefix+'.CurrentItem','');count=result.get(prefix+'.NumAllItems','')
                if not all(isinstance(text,str) and text.isascii() and text.isdecimal() and len(text)<=6 for text in (current,count)):continue
                if result.get(prefix+'.ListItem.Property(sofatv.selection_model)')!=value[2]:continue
                if int(count)!=value[1] or not 1<=int(current)<=value[1]:continue
                empty[ident]=int(current)-1  # Flat SofaTV lists never add a parent-folder sentinel.
                self._rememberSelection(ident,empty[ident])
            return empty
        except (ValueError,TypeError,RuntimeError,OSError):return empty

    def selectedPosition(self,control_id,focus=None):
        return self.selectedPositions((control_id,),focus).get(control_id,-1)

    def _rememberSelection(self,control_id,position):
        model=getattr(self,'_sofatv_selection_models',{}).get(control_id)
        if model and type(position) is int and 0<=position<model[1]:
            self._sofatv_selection_paint[control_id]=(position,model[1],getattr(self,'generation',None),MODALS.home_epoch,getattr(self,'view',None))

    def selectListItem(self,control_id,position):
        model=getattr(self,'_sofatv_selection_models',{}).get(control_id)
        if not model or type(position) is not int or not 0<=position<model[1]:return
        self._rememberSelection(control_id,position)  # Intent is for painting only.
        self.getControl(control_id).selectItem(position)

    def paintPositions(self,old_counts):
        # Rebuild-only fallback: never call this to activate a row. A native
        # onInit may arrive while the identified closing Guide still unwinds.
        result=self.selectedPositions(tuple(old_counts))
        completion=getattr(self,'_home_completion_paint',None)
        completing=(isinstance(completion,tuple) and len(completion)==4
            and getattr(self,'_home_request',None)==completion[:2]
            and (getattr(self,'generation',None),MODALS.home_epoch,getattr(self,'window_id',None))==(completion[0],completion[2],completion[3])
            and getattr(self,'_home_action_depth',0)==1 and getattr(self,'view',None)=='home'
            and not MODALS.stack and not MODALS.opening_home and not MODALS.closing
            and not getattr(self,'_home_native_pending',False))
        if (not getattr(self,'ready',False) or getattr(self,'_closing',False) or
                (getattr(self,'returning_home',False) and not completing) or getattr(self,'home_cancelled',False) or MODALS.pending is not None):return result
        context=(getattr(self,'generation',None),MODALS.home_epoch,getattr(self,'view',None))
        for ident,count in old_counts.items():
            saved=getattr(self,'_sofatv_selection_paint',{}).get(ident)
            if result[ident]<0 and saved and saved[1]==count and saved[2:]==context and 0<=saved[0]<count:result[ident]=saved[0]
        return result
