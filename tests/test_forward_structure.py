"""The preview and attachment lookup must agree on forward boundaries."""
import unittest
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from wx4.forward import build_forward
from wx4.reader import Wx4Data


class ForwardStructureTests(unittest.TestCase):
    def parse(self, body, wrapper='recorditem'):
        data = object.__new__(Wx4Data)
        data.wxid = 'me'
        xml = f'<appmsg><type>19</type><{wrapper}><![CDATA[{body}]]></{wrapper}></appmsg>'
        parent = {'content':xml, 'create_time':1800000015, '_record_directory':'0123456789abcdef'}
        parent.update(data._describe_appmsg(parent, {'extra':{}}, ET.fromstring(xml)))
        record = build_forward(data, parent)
        self.assertEqual(parent['extra']['forward_count'], 2)
        self.assertEqual(record['total'], 2)
        return record['messages']

    def test_direct_items_keep_their_own_positions_and_metadata(self):
        body = ('<dataitem datatype="17"><recorditem><recordinfo><datalist>'
                '<dataitem datatype="8"><datatitle>nested.pdf</datatitle></dataitem>'
                '</datalist></recordinfo></recorditem></dataitem>'
                '<dataitem datatype="8"><datatitle>outer.pdf</datatitle></dataitem>')
        for tag in ('datalist', 'recordinfo'):
            with self.subTest(root=tag):
                group, outer = self.parse(f'<{tag}>{body}</{tag}>')
                inner, = group['forward']['messages']
                self.assertEqual(group['extra']['title'], '转发的聊天记录')
                self.assertEqual(inner['_forward_cache']['index'], '0_0')
                self.assertEqual(outer['_forward_cache']['index'], '1')
                self.assertEqual(outer['extra']['filename'], 'outer.pdf')

    def test_embedded_appmsg_supplies_the_nested_record(self):
        app = ('<appmsg><type>19</type><recorditem><recordinfo><datalist>'
               '<dataitem datatype="8"><datatitle>leaf.pdf</datatitle></dataitem>'
               '</datalist></recordinfo></recorditem></appmsg>')
        direct = '<recorditem><datalist><dataitem datatype="8"><datatitle>direct.pdf</datatitle></dataitem></datalist></recorditem>'
        for record, name in (('', 'leaf.pdf'), ('<recorditem/>', 'leaf.pdf'), (direct, 'direct.pdf')):
            with self.subTest(name=name):
                group, outer = self.parse(f'<datalist><dataitem datatype="17"><datadesc>{escape(app)}</datadesc>'
                                          f'{record}</dataitem><dataitem datatype="1"><datadesc>outer</datadesc></dataitem></datalist>')
                leaf, = group['forward']['messages']
                self.assertEqual(leaf['extra']['filename'], name)
                self.assertEqual(leaf['_forward_cache']['index'], '0_0')
                self.assertEqual(outer['_forward_cache']['index'], '1')

    def test_mixed_record_wrappers_do_not_skip_the_middle_record(self):
        digest = 'A1'*16
        body = ('<recordinfo><datalist><dataitem datatype="17"><recorditem><recordinfo><datalist>'
                '<dataitem datatype="17"><recordxml><recordinfo><datalist>'
                f'<dataitem datatype="8"><datatitle>leaf.pdf</datatitle><fullmd5> {digest} </fullmd5></dataitem>'
                '</datalist></recordinfo></recordxml></dataitem>'
                '<dataitem datatype="8"><datatitle>middle.pdf</datatitle><fullmd5>bad</fullmd5></dataitem>'
                '</datalist></recordinfo></recorditem></dataitem>'
                '<dataitem datatype="1"><datadesc>outer</datadesc></dataitem></datalist></recordinfo>')
        group, _ = self.parse(body, 'recordxml')
        nested, middle = group['forward']['messages']
        leaf, = nested['forward']['messages']
        self.assertEqual(leaf['_forward_cache']['index'], '0_0_0')
        self.assertEqual(leaf['_forward_md5'], digest.lower())
        self.assertEqual(middle['_forward_cache']['index'], '0_1')
        self.assertNotIn('_forward_md5', middle)
