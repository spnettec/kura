# SPDX-License-Identifier: EPL-2.0
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'main/resources/unfiltered/pkg/bin'))
from kura_nm_handback import Failure, PID, require_projection


def settings(addr):
    return {'ipv4': {'method': {'type':'s','data':'manual'}, 'address-data': {'type':'aa{sv}','data':[
        {'address': {'type':'s','data':addr}, 'prefix': {'type':'u','data':24}}]}}}


class HandbackProjectionTest(unittest.TestCase):
    def setUp(self):
        props = [('ip4.status','netIPv4StatusEnabledLAN'), ('dhcpClient4.enabled','false'),
                 ('ip4.address','192.0.2.10'), ('ip4.prefix','24')]
        self.source = (f'<configurations xmlns="http://eurotech.com/esf/2.0"><configuration pid="{PID}"><properties>'
                       + ''.join(f'<property name="net.interface.eth1.config.{k}" array="false" encrypted="false">'
                                 f'<value>{v}</value></property>' for k,v in props)
                       + '</properties></configuration><configuration pid="other"><properties/></configuration></configurations>').encode()
        a, b = settings('192.0.2.10'), settings('192.0.2.12')
        self.row = {'interface':'eth1','sourceSettings':a,'sourceApplied':a,'settings':b,'applied':b}
        self.target = self.source.replace(b'192.0.2.10', b'192.0.2.12')

    def test_exact_archived_address_change(self):
        self.assertEqual(['net.interface.eth1.config.ip4.address'],
                         require_projection(self.source,self.target,{'profiles':[self.row]}))

    def test_original_bindings_and_other_configuration(self):
        for source, target in [(self.source.replace(b'.10',b'.15'),self.target),
                               (self.source,self.target.replace(b'pid="other"',b'pid="changed"')),
                               (self.source,self.target.replace(b'.12',b'.13'))]:
            with self.subTest(), self.assertRaises(Failure):
                require_projection(source,target,{'profiles':[self.row]})

    def test_disagreeing_applied_or_unrepresentable_change(self):
        for replacement in [settings('192.0.2.14'), self.row['applied'] | {'proxy':{'dummy':'changed'}}]:
            with self.subTest(), self.assertRaises(Failure):
                require_projection(self.source,self.target,{'profiles':[self.row | {'applied':replacement}]})

    def test_reject_duplicate_rows(self):
        with self.assertRaises(Failure):
            require_projection(self.source,self.target,{'profiles':[self.row,copy.deepcopy(self.row)]})


if __name__ == '__main__':
    unittest.main()
