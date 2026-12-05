import json
from pathlib import Path
import tempfile
import unittest
from workbuddy_interactions import WorkBuddyInteractions
from integrated_bridge import select_lamp


class InteractionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root/'projects/test/one.jsonl'
        self.path.parent.mkdir(parents=True)
        self.reader = WorkBuddyInteractions(self.root)

    def write(self, name='AskUserQuestion', questions=None, at=100000, sid='one', call='c1', output=False):
        d = {'type':'function_call_output' if output else 'function_call', 'name':name,
             'sessionId':sid, 'callId':call, 'timestamp':at,
             'arguments': {'questions': questions or []}}
        with self.path.open('a') as f:f.write(json.dumps(d)+'\n')

    def test_choices_text_and_mixed(self):
        for questions,expected in [([{'options':['a','b']}],'choice'),
                                   ([{'question':'text'}],'user_input'),
                                   ([{'options':['a']},{}],'user_input')]:
            self.path.write_text('')
            self.write(questions=questions)
            self.assertEqual(self.reader.classify('one',99,100),expected)

    def test_execution_permission_and_unknown_widget(self):
        self.write(name='Bash')
        self.assertEqual(self.reader.classify('one',99,100),'permission')
        self.write(name='mcp__widget__show',at=100500,call='c2')
        self.assertEqual(self.reader.classify('one',99,101),'unknown')

    def test_old_resolved_other_session_and_future_do_not_light(self):
        self.write(questions=[{'options':['a']}])
        self.assertEqual(self.reader.classify('one',101,102),'unknown')
        self.write(at=100100,output=True)
        self.write(at=100200,sid='other',call='c2')
        self.write(at=200000,call='c3')
        self.assertEqual(self.reader.classify('one',99,101),'unknown')

    def test_corrupt_and_chat_prose_are_not_classified(self):
        self.path.write_text('{broken}\n'+json.dumps({'type':'message','content':'AskUserQuestion'})+'\n')
        self.assertEqual(self.reader.classify('one',99,100),'unknown')
        self.assertEqual(self.reader.classify('../escape',99,100),'unknown')

    def test_cross_app_priority_and_green_requires_other_work(self):
        sources={'codex':{'healthy':True,'wait_color':'BLUE','motor':'STOP'},
                 'workbuddy':{'healthy':True,'wait_color':'RED','light':True,'motor':'STOP'}}
        self.assertEqual(select_lamp(sources,True),'RED')
        sources['workbuddy']={'healthy':True,'unread_completion':True,'motor':'STOP'}
        self.assertFalse(select_lamp(sources,False))
        sources['codex']['motor']='RUN HIGH'
        self.assertEqual(select_lamp(sources,False),'GREEN')

if __name__ == '__main__':unittest.main()
