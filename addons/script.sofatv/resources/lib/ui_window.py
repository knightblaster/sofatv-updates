"""Keep one Python binding wrapper per static control for a window lifetime."""


class HomeReturn(Exception):
    """Cancel an entire owned action, rather than one nested picker step."""


def home_action(callback):
    def run(*args,**kwargs):
        try:return callback(*args,**kwargs)
        except HomeReturn:return None
    run.__name__=callback.__name__
    return run


class ModalRegistry:
    """Own child-window lifetimes and defer Home until their frames unwind."""
    def __init__(self):self.stack=[];self.pending=None;self.closing=False
    def enter(self,window):
        if self.pending is not None:raise HomeReturn()
        if len(self.stack)>=16:raise RuntimeError('Too many SofaTV child screens')
        token=object();self.stack.append((token,window));return token
    def leave(self,token):
        self.stack=[entry for entry in self.stack if entry[0] is not token]
        self.complete()
    def owns(self,window_id):
        return any(getattr(window,'window_id',None)==window_id for _,window in self.stack)
    def return_home(self,owner,callback,can_complete):
        self.pending=(owner,callback,can_complete);self.closing=True
        try:
            for _,window in reversed(self.stack):
                cancel=getattr(window,'cancel_for_home',None)
                if cancel:cancel()
                else:window.close()
        finally:self.closing=False
        self.complete()
    def cancel(self,owner):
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

    def getControl(self,control_id):
        controls=getattr(self,'_sofatv_controls',None)
        if controls is None:
            controls={};self._sofatv_controls=controls
        if control_id not in controls:
            # A failed native lookup never enters the cache. Do not change
            # binding reference counts; the owning window owns this dictionary.
            controls[control_id]=super().getControl(control_id)
        return controls[control_id]
