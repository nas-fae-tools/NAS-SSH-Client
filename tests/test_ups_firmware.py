"""Read-only NUT fixture tests; no NAS, socket or login required."""
import json
import stat
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from remote import ups_probe as ups
from ssh_core import Session

LIVE = {'ups.mfr': 'UGREEN', 'ups.model': 'US7000', 'ups.status': 'OL', 'outlet.id': '3440', 'outlet.1.id': '12'}


class UPSProbe(unittest.TestCase):
    def test_exact_strings_only(self):
        for model, code, expected in [('US7000','3440','V3.44'),('US3000','33','V3.3'),('US3000','37','V3.7'),('US3000','0037',None),
                                      ('US7000','3441',None),('US3000','34',None),('US7000','33',None),('OTHER','3440',None),('US7000','37',None)]:
            row = ups.firmware({**LIVE,'ups.model':model,'outlet.id':code},'upsc','ups4')
            self.assertEqual(row['version'], expected)
            self.assertEqual(row['confidence'], 'estimated' if expected else 'unknown')
            self.assertEqual(row['raw'], code)

    def test_main_version_text_before_estimate_and_no_aux_fallback(self):
        values = ups.parse(['Init SSL without certificate database', 'ups.firmware: 03.4400:rev2',
                            'ups.firmware.aux: 1.2','driver.version: 3.0','ups.serial: 1234'])
        self.assertEqual(values, {'ups.firmware':'03.4400:rev2'})
        row = ups.firmware({**LIVE, **values}, 'upsc', 'ups4')
        self.assertEqual((row['version'],row['confidence']), ('03.4400:rev2','reported'))
        for empty in ('0','-','N/A','unknown','NULL','None','未上报','NA',''):
            self.assertIsNone(ups.firmware({**LIVE,'outlet.id':'','ups.firmware':empty,'ups.firmware.aux':'1.2'},'upsc','ups4')['version'])

    def test_no_cross_model_or_vendor(self):
        self.assertIsNone(ups.firmware({**LIVE,'ups.mfr':'OTHER','ups.firmware':'1.23'},'upsc','ups4'))
        for conflict in [{'device.mfr':'OTHER'},{'device.model':'US3000'}]:
            with self.assertRaises(ValueError):ups.firmware({**LIVE, **conflict},'upsc','ups4')
        with self.assertRaises(ValueError):ups.parse(['ups.model: US7000','ups.model: US3000'])

    def test_status_must_be_live(self):
        for status in ('','OFF','WAIT','STALE','OL OFFLINE','OL NOCOMM','DATASTALE'):
            self.assertIsNone(ups.firmware({**LIVE,'ups.status':status},'upsc','ups4')['version'])
        self.assertEqual(ups.firmware({**LIVE,'ups.status':'OB LB'},'upsc','ups4')['version'],'V3.44')

    def test_driver_requires_one_complete_fresh_reply(self):
        lines=['SETINFO %s "%s"' % pair for pair in LIVE.items()]
        for tail in (['DATASTALE','DATAOK','DUMPDONE'],['DATAOK'],['DUMPDONE'],['DATAOK','DATASTALE','DUMPDONE']):
            with self.assertRaises(ValueError):ups.parse(lines+tail,driver=True)
        reply=ups.parse(lines+['DATAOK','DUMPDONE','SETINFO outlet.id "37"'],driver=True)
        self.assertEqual(reply['outlet.id'],'3440')

    def test_single_target_no_automatic_selection(self):
        for names in (['a','b'],['bad@localhost'],['-abc'],['../ups0']):
            with patch.object(ups,'upsc',return_value=names) as cmd, patch.object(ups,'driver_data') as sock:
                self.assertNotIn('firmware',ups.probe());cmd.assert_called_once();sock.assert_not_called()
        with patch.object(ups,'driver_data',side_effect=PermissionError()), patch.object(ups,'upsc',side_effect=[['other-1'],['%s: %s'%p for p in LIVE.items()]]) as cmd:
            self.assertEqual(ups.probe()['firmware']['target'],'other-1')
            self.assertEqual(cmd.call_args.args,('other-1@localhost',))

    def read_pair(self, primary, alternate):
        lines = ['%s: %s' % pair for pair in primary.items()]
        with patch.object(ups, 'upsc', side_effect=[['ups0'], lines]), \
                patch.object(ups, 'driver_data', return_value=alternate,
                             side_effect=alternate if isinstance(alternate, Exception) else None) as sock:
            data = ups.probe()
            return data, sock

    def test_live_source_priority_and_exact_report(self):
        primary = {**LIVE, 'battery.charge':'94', 'ups.firmware':''}
        direct = {**LIVE, 'ups.firmware':'V3.4400', 'battery.charge':'20'}
        data, sock = self.read_pair(direct, AssertionError('unnecessary socket read'))
        sock.assert_not_called()
        self.assertEqual(data['firmware']['version'], 'V3.4400')
        for code in ('3440', '3441', ''):
            data, sock = self.read_pair({**primary, 'outlet.id':code}, direct)
            self.assertEqual(sock.call_args.args[0], 'ups0')
            fw = data['firmware']
            self.assertEqual((fw['version'], fw['transport'], fw['confidence']),
                             ('V3.4400', 'nut_socket', 'reported'))
            self.assertEqual(data['battery'], '94')
        for code in ('0', 'N/A', ''):
            data, _ = self.read_pair({**primary, 'outlet.id':code}, LIVE)
            self.assertEqual(data['firmware']['version'], 'V3.44')
            self.assertEqual(data['firmware']['transport'], 'nut_socket')

    def test_driver_failure_does_not_erase_valid_sample_or_invent_version(self):
        for alternate in (TimeoutError(), PermissionError(), OSError(), ValueError('过期'),
                          {**LIVE, 'ups.status':'WAIT'}, {'ups.status':'OL'}):
            data, _ = self.read_pair(LIVE, alternate)
            self.assertEqual(data['firmware']['version'], 'V3.44')
            self.assertEqual(data['firmware']['transport'], 'upsc')
            self.assertNotIn('reason', data)
        data, _ = self.read_pair({**LIVE, 'outlet.id':'3450'}, PermissionError())
        self.assertIsNone(data['firmware']['version'])
        self.assertIn('无权', data['firmware']['reason'])
        data, _ = self.read_pair(LIVE, {**LIVE, 'outlet.id':'3450'})
        self.assertIsNone(data['firmware']['version'])
        self.assertIn('不一致', data['firmware']['reason'])
        data, _ = self.read_pair(LIVE, {**LIVE, 'ups.model':'US3000', 'ups.firmware':'V3.3'})
        self.assertNotIn('firmware', data)
        data, sock = self.read_pair({**LIVE, 'driver.name':'snmp-ups'}, LIVE)
        sock.assert_not_called()
        self.assertIsNone(data['firmware']['version'])

    def test_discovery_ignores_pid_and_links_but_not_second_socket(self):
        def entry(name, mode):
            def inspect(*, follow_symlinks):
                self.assertFalse(follow_symlinks)
                return SimpleNamespace(st_mode=mode)
            return SimpleNamespace(name='usbhid-ups-' + name, stat=inspect)
        entries = [entry('ups0.pid', stat.S_IFREG), entry('link', stat.S_IFLNK)]
        with patch.object(ups.os, 'scandir', side_effect=lambda path: nullcontext(entries)), \
                patch.object(ups, 'upsc', side_effect=FileNotFoundError()), \
                patch.object(ups, 'driver_data', return_value={**LIVE, 'ups.model':'US3000', 'outlet.id':'33'}) as sock:
            self.assertNotIn('firmware', ups.probe())
            entries.append(entry('ups0', stat.S_IFSOCK))
            fw = ups.probe()['firmware']
            self.assertEqual((fw['target'], fw['version'], fw['transport']), ('ups0','V3.3','nut_socket'))
            entries.append(entry('ups1', stat.S_IFSOCK))
            self.assertNotIn('firmware', ups.probe())
            sock.assert_called_once()

    def test_socket_fallback_never_mixes_fields(self):
        with patch.object(ups,'upsc',side_effect=[['ups7'],TimeoutError()]), patch.object(ups,'driver_data',return_value=LIVE) as sock:
            fw=ups.probe('UGREEN','US7000')['firmware']
            self.assertEqual((fw['transport'],fw['version']),('nut_socket','V3.44'))
            self.assertEqual(sock.call_args.args[0],'ups7')
        for other in ['OTHER','UGREEN']:
            with patch.object(ups,'upsc',side_effect=[['ups7'],['ups.mfr: UGREEN','ups.model: US3000','ups.status: WAIT']]), patch.object(ups,'driver_data',return_value={**LIVE,'ups.mfr':other}):
                self.assertNotIn('firmware',ups.probe())
        with patch.object(ups,'upsc',side_effect=[['ups7'],TimeoutError()]), patch.object(ups,'driver_data',side_effect=PermissionError()):
            self.assertIn('无权',ups.probe()['reason'])


class DeviceUPS(unittest.IsolatedAsyncioTestCase):
    async def read(self, cfg, sample):
        s=Session('fixture','NAS','offline',22,'test','test',None,None)
        result=SimpleNamespace(stdout=json.dumps(sample), returncode=0)
        s.conn=SimpleNamespace(run=AsyncMock(return_value=result),is_closed=lambda:False)
        sections={0:'Linux',1:'fixture',5:'test',23:json.dumps(cfg)}
        raw=''.join('__NSSH38_%d__\n%s\n'%(i,sections.get(i,'')) for i in range(29))
        s._sudo_capture=AsyncMock(side_effect=lambda cmd,**kw:raw if '__NSSH38_0__' in cmd else '')
        return await s.get_device_info(),s.conn.run

    async def test_unprivileged_live_firmware_even_with_good_battery(self):
        cfg={'usb_ups_connected':True,'ups_info':{'supplier':'UGREEN','product_mode':'US7000','battery_capacity':'99'},
             'ups_firmware_info':{'ups_firmware_version':'cached'}}
        data,run=await self.read(cfg,{'brand':'UGREEN','model':'US7000','battery':'100','runtime':'65535','firmware':ups.firmware(LIVE,'upsc','ups5')})
        self.assertEqual((data['ups_battery'],data['ups_firmware']['version']),('100','V3.44'))
        self.assertNotIn('sudo',run.await_args.args[0]);self.assertNotIn('cached',str(data))
        data,_=await self.read(cfg,{})
        self.assertIsNone(data['ups_firmware']['version'])

    async def test_other_brand_and_network_skip_probe(self):
        for mode,brand in [('usb','OTHER'),('snmp','UGREEN')]:
            data,run=await self.read({mode+'_ups_connected':True,'ups_info':{'supplier':brand}}, {})
            self.assertNotIn('ups_firmware',data);run.assert_not_awaited()

    async def test_disconnected_config_does_not_supply_stale_identity(self):
        data,_=await self.read({'usb_ups_connected':False,'ups_info':{'supplier':'OLD','product_mode':'OLD','battery_capacity':'1'}},
            {'brand':'UGREEN','model':'US7000','battery':'93','runtime':'65535','firmware':ups.firmware(LIVE,'upsc','ups0')})
        self.assertEqual((data['ups_brand'],data['ups_model'],data['ups_battery']),('UGREEN','US7000','93'))
        self.assertEqual(data['ups_firmware']['version'],'V3.44')
