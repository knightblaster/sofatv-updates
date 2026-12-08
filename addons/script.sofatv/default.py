"""Keep remote commands independent of the television window's object graph."""
import sys
import os

import xbmc

ROOT=os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:sys.path.insert(0,ROOT)


def main(argv=None):
    args=sys.argv if argv is None else argv
    command=args[1] if len(args)>1 else ''
    from resources.lib.shortcuts import dispatch,publish,publish_ui
    if publish(command) or dispatch(command):return
    if publish_ui(command):return
    if command not in ('controls','guide','recordings'):
        if publish_ui('home'):return
    if command in ('controls','guide','recordings'):
        from resources.lib.shortcuts import open_store
        from resources.lib import ui_screens
        action={'controls':ui_screens.show_controls,'guide':ui_screens.show_guide,'recordings':ui_screens.show_library}[command]
        action(open_store());return
    from resources.lib.television import main as show_home
    show_home(args)


if __name__=='__main__':main()
