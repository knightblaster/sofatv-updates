"""Native observer semantics: viewport rows are not absolute selections."""
from pathlib import Path
import ast,json,sys,types,unittest,xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'tools/qa/bridge_service.py'


def observer(current_item='8',viewport='3',size='8',label='Use selected days'):
    labels={'Control.GetLabel(901)':'Back','Control.GetLabel(900)':label,
      'Container(900).NumItems':size,'Container(900).CurrentItem':current_item,
      'Container(900).Position':viewport,'Container(900).ListItem.Label':label,
      'Window(Home).Property(sofatv.running)':'true'}
    calls=[]
    def rpc(raw):
        request=json.loads(raw);calls.append(request)
        if request['method']=='GUI.GetProperties':result={'currentwindow':{'id':13001,'label':'SofaTV'},'currentcontrol':{'label':label}}
        elif request['method']=='XBMC.GetInfoLabels':result={name:labels.get(name,'') for name in request['params']['labels']}
        elif request['method']=='XBMC.GetInfoBooleans':result={name:name=='Control.HasFocus(900)' for name in request['params']['booleans']}
        else:raise AssertionError('Unexpected native operation: '+request['method'])
        return json.dumps({'jsonrpc':'2.0','id':1,'result':result})
    namespace={'Path':Path,'json':json,'ET':ET,'xml_cache':{},
      'xbmc':types.SimpleNamespace(executeJSONRPC=rpc,getCondVisibility=lambda condition:True),
      # Deliberately no Window/getControl APIs: observer state must remain safe
      # during custom WindowXML destruction and use native labels/conditions.
      'xbmcgui':types.SimpleNamespace(getCurrentWindowDialogId=lambda:13001),
      'xbmcvfs':types.SimpleNamespace(translatePath=lambda path:str(ROOT/'addons/script.sofatv'))}
    names={'visible_conditions','current_xml','state'}
    nodes=[node for node in ast.parse(SOURCE.read_text()).body if isinstance(node,ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(SOURCE),'exec'),namespace)
    return namespace['state']([900]),calls


class ObserverSelectionTests(unittest.TestCase):
    def test_scrolled_menu_keeps_absolute_selection_and_explicit_viewport_position(self):
        state,calls=observer();row=state['controls']['900']
        self.assertEqual(state['screen'],'SofaTVMenu.xml');self.assertEqual(state['focus'],900)
        self.assertEqual(row['selected'],7);self.assertEqual(row['selected_viewport_position'],3)
        self.assertEqual(row['selected_label'],'Use selected days');self.assertEqual(row['size'],8)
        self.assertTrue(state['focus_visible']);self.assertTrue(state['focus_enabled'])
        self.assertIn('Container(900).CurrentItem',[label for call in calls if call['method']=='XBMC.GetInfoLabels' for label in call['params']['labels']])
    def test_first_and_empty_list_positions_follow_native_absolute_index_contract(self):
        state,_=observer(current_item='1',viewport='0');self.assertEqual(state['controls']['900']['selected'],0)
        state,_=observer(current_item='0',viewport='-1',size='0',label='');row=state['controls']['900']
        self.assertEqual(row['selected'],-1);self.assertEqual(row['selected_viewport_position'],-1);self.assertEqual(row['size'],0)
    def test_missing_absolute_label_never_silently_uses_a_viewport_row(self):
        for value in ('','NaN','-1'):
            state,_=observer(current_item=value,viewport='3');row=state['controls']['900']
            self.assertNotIn('selected',row);self.assertEqual(row['selected_viewport_position'],3)
            self.assertEqual(row['selected_label'],'Use selected days')


if __name__=='__main__':unittest.main()
