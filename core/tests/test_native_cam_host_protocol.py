"""Faulty trusted transport/owned-state consistency tests, not native computation.

Actual analytic CLI/CadOps computation is qualified separately in the live lane.
"""
import base64
import copy
import os
import subprocess
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from hephaestus.core.executor.sandbox import native_cam_adapter as adapter
from hephaestus.core.executor.sandbox import native_cam_host as host
from hephaestus.core.executor.sandbox import native_cam_host_protocol as protocol
from hephaestus.core.executor.sandbox.execution_mvp_protocol import canonical, digest
from hephaestus.core.executor.sandbox.native_cam_execution import PROTOCOL, NativeProfile
from hephaestus.core.executor.sandbox.native_cam_input import read_regular


class HostProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        epoch = self.root / 'epoch'
        epoch.write_bytes(b'{}')
        self.req = protocol.make_request(
            epoch, self.root / 'out', self.root / 'state', dependency_root=self.root,
            dependency_sha256='d' * 64, profile=NativeProfile(seconds=60),
            deadline=time.monotonic() + 60,
        )
        job = self.req['job']
        self.jd = self.root / 'state' / ('job-' + job)
        self.jd.mkdir(parents=True)
        (self.jd / 'inputs').mkdir()
        (self.jd / 'inputs/epoch.json').write_bytes(b'{}')
        profile = asdict(NativeProfile(seconds=59))
        unit = 'heph-exec-mvp-' + job + '.service'
        descriptor = canonical({'epoch_sha256': self.req['epoch_sha256'],
                                'dependency_sha256': self.req['dependency_sha256']})
        sources = {'dependency_manifest': self.req['dependency_sha256'], 'test.py': 'a' * 64}
        binding = {'job': job, 'protocol': PROTOCOL, 'input_sha256': digest(descriptor),
                   'config_sha256': digest(canonical(profile)),
                   'source_sha256': digest(canonical(sources))}
        facts = dict.fromkeys(protocol._FACT_INTS, 0)
        facts.update(dict.fromkeys(protocol._FACT_STRINGS, ''))
        facts.update(Id=unit, LoadState='loaded', InvocationID='b' * 32,
                     ActiveState='active', SubState='running',
                     ControlGroup=f'/user.slice/user-{os.getuid()}.slice/user@{os.getuid()}.service/app.slice/{unit}',
                     ControlGroupId=123, MainPID=123, Delegate=0, Restart='no',
                     KillMode='control-group', SendSIGKILL=1, TimeoutStopUSec=2000000,
                     MemoryMax=profile['memory'], MemorySwapMax=0, TasksMax=profile['tasks'],
                     CPUQuotaPerSecUSec=2000000, RuntimeMaxUSec=59000000, ExitType='cgroup',
                     Type='exec', CollectMode='inactive', NoNewPrivileges=1, OOMPolicy='kill',
                     NRestarts=0, Result='success')
        terminal = facts | dict(ActiveState='inactive', SubState='dead', MainPID=0,
                               ControlGroup='', ExecMainCode=1)
        pressure = {'inode': 1, 'memory.events': {'max': 0, 'oom': 0, 'oom_kill': 0},
                    'pids.events': {'max': 0}}
        self.receipt = dict(job=job, unit=unit, binding=binding,
                            status='success', cleanup='confirmed',
                            initial=facts, terminal=terminal, error=None, counters={},
                            stdout_bytes=2, stderr_bytes=0, stdout_sha256=digest(b'{}'),
                            stderr_sha256=digest(b''),
                            published=str(self.root / 'out' / (job + '.json')),
                            pressure_before=pressure, pressure_after=copy.deepcopy(pressure))
        self.intent = dict(unit=unit, profile=profile, headroom={}, argv=[], host_request=self.req,
                           request=dict(binding=binding, config=profile,
                                        input_b64=base64.b64encode(descriptor).decode()))
        self.save('intent.json', self.intent)
        self.save('sources.json', sources)
        self.save('identity.json', facts)
        self.save('receipt.json', self.receipt)
        self.save('termination.json', self.receipt | {'status': 'validated', 'published': None})
        (self.root / 'out').mkdir()
        Path(self.receipt['published']).write_bytes(b'{}')

    def save(self, name, obj):
        (self.jd / name).write_bytes(canonical(obj))

    def test_consistent_owned_fixture_and_fresh_identity(self):
        self.assertEqual(protocol.validate_receipt(self.receipt, self.req), self.receipt)
        req = self.req | {'nonce': 'e' * 32}
        with self.assertRaises(protocol.NativeControllerUnknown):
            protocol.validate_receipt(self.receipt, req)
        req = self.req | {'job': 'e' * 32}
        with self.assertRaises(protocol.NativeControllerUnknown):
            protocol.validate_receipt(self.receipt, req)

    def test_closed_request_every_field_missing_extra_wrong_type(self):
        for key in self.req:
            for value in (None, [], {}, True):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    protocol.validate_request(self.req | {key: value})
            bad = self.req.copy()
            del bad[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                protocol.validate_request(bad)
        for bad in (self.req | {'extra': 0}, self.req | {'seconds': 1},
                    self.req | {'deadline': float('nan')}, self.req | {'deadline': float('inf')},
                    self.req | {'epoch': '/tmp/../bad'}, self.req | {'state': 'relative'},
                    self.req | {'job': '../bad'}, self.req | {'dependency_sha256': 'bad'}):
            with self.assertRaises(ValueError):
                protocol.validate_request(bad)

    def test_closed_ack_and_correlation(self):
        ack = dict(protocol=protocol.HOST_PROTOCOL, request=self.req, receipt=self.receipt)
        self.assertEqual(protocol.validate_ack(canonical(ack), self.req), self.receipt)
        variants = [[], {}, {'cleanup': 'confirmed'}, ack | {'extra': 1},
                    ack | {'request': self.req | {'nonce': 'f' * 32}},
                    ack | {'protocol': 1}, ack | {'receipt': None}]
        for bad in variants:
            with self.subTest(bad=type(bad)), self.assertRaises(protocol.NativeControllerUnknown):
                protocol.validate_ack(canonical(bad), self.req)
        for wire in (b'', b'{', b'[]', b'x' * 65537, b'{"x":1,"x":1}', b'{"x":NaN}',
                     b'{"x":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}'):
            with self.assertRaises(protocol.NativeControllerUnknown):
                protocol.validate_ack(wire, self.req)

    def test_closed_receipt_every_level_even_if_durable_copy_matches(self):
        paths = [(), ('binding',), ('initial',), ('terminal',),
                 ('pressure_before',), ('pressure_after',)]
        for path in paths:
            target = self.receipt
            for key in path:
                target = target[key]
            for key in (*target, '__extra'):
                bad = copy.deepcopy(self.receipt)
                node = bad
                for part in path:
                    node = node[part]
                if key == '__extra':
                    node[key] = 0
                else:
                    del node[key]
                self.save('receipt.json', bad)
                with (self.subTest(path=path, key=key),
                      self.assertRaises(protocol.NativeControllerUnknown)):
                    protocol.validate_receipt(bad, self.req)

    def test_binding_output_and_terminal_consistency(self):
        variants = [(('job',), 'a' * 32), (('binding', 'job'), 'a' * 32),
                    (('binding', 'input_sha256'), 'a' * 64),
                    (('binding', 'config_sha256'), 'a' * 64),
                    (('binding', 'source_sha256'), 'a' * 64),
                    (('terminal', 'InvocationID'), 'a' * 32),
                    (('terminal', 'MainPID'), 1), (('terminal', 'ControlPID'), True),
                    (('terminal', 'ExecMainStatus'), 2), (('terminal', 'ActiveState'), 'active'),
                    (('terminal', 'ControlGroupId'), 124), (('terminal', 'Delegate'), 1),
                    (('stdout_bytes',), True), (('stdout_bytes',), 3),
                    (('published',), str(self.root / 'wrong.json')),
                    (('pressure_after', 'memory.events', 'oom'), 1),
                    (('status',), 'worker_failed'), (('error',), 'arbitrary')]
        for path, value in variants:
            bad = copy.deepcopy(self.receipt)
            node = bad
            for part in path[:-1]:
                node = node[part]
            node[path[-1]] = value
            self.save('receipt.json', bad)
            with self.subTest(path=path), self.assertRaises(protocol.NativeControllerUnknown):
                protocol.validate_receipt(bad, self.req)

    def test_missing_owned_facts_and_changed_output(self):
        for name in ('intent.json', 'receipt.json', 'identity.json', 'sources.json',
                     'termination.json', 'inputs/epoch.json'):
            path = self.jd / name
            saved = path.read_bytes()
            path.unlink()
            with self.subTest(name=name), self.assertRaises(protocol.NativeControllerUnknown):
                protocol.validate_receipt(self.receipt, self.req)
            path.write_bytes(saved)
        Path(self.receipt['published']).write_bytes(b'[]')
        with self.assertRaises(protocol.NativeControllerUnknown):
            protocol.validate_receipt(self.receipt, self.req)

    def test_owned_cancel_is_definite_only_with_terminal_and_cancel_facts(self):
        bad = self.receipt | dict(status='cancelled', published=None)
        self.save('receipt.json', bad)
        with self.assertRaises(protocol.NativeControllerUnknown):
            protocol.validate_receipt(bad, self.req)
        self.save('cancel', {'request': 'cancel', 'job': self.req['job']})
        self.assertEqual(protocol.validate_receipt(bad, self.req), bad)
        self.save('receipt.json', self.receipt)
        with self.assertRaises(protocol.NativeControllerUnknown):
            protocol.validate_receipt(self.receipt, self.req)

    def test_quarantine_blocks_new_controller_admission_without_manager(self):
        from hephaestus.core.executor.sandbox import execution_mvp as controller
        # Fixture parents use default mkdir mode; production state must be private.
        (self.root / 'state').chmod(0o700)
        (self.root / 'out').chmod(0o700)
        protocol.quarantine(self.req)
        protocol.quarantine(self.req | {'nonce': 'f' * 32})
        before = set((self.root / 'state').glob('job-*'))
        with (patch.object(controller, 'Manager') as manager,
              self.assertRaises(controller.Unavailable)):
            controller.run(self.root / 'epoch', self.root / 'out', self.root / 'state')
        manager.assert_not_called()
        self.assertEqual(before, set((self.root / 'state').glob('job-*')))

    def test_nofollow_regular_bounded_request_and_ack(self):
        regular = self.root / 'regular'
        regular.write_bytes(b'abc')
        link = self.root / 'link'
        link.symlink_to(regular)
        fifo = self.root / 'fifo'
        os.mkfifo(fifo)
        for path in (link, fifo, self.root):
            with self.subTest(path=path.name), self.assertRaises((OSError, ValueError)):
                read_regular(path, 8192)
        with self.assertRaises(ValueError):
            read_regular(regular, 2)
        with patch.object(host.sys, 'argv', ['host', str(fifo), str(self.root / 'ack')]), \
                patch.object(host, 'run_epoch') as run:
            self.assertEqual(host.main(), 2)
        run.assert_not_called()

    def test_actual_host_startup_ignores_ambient_user_site_and_python_environment(self):
        home = self.root / 'home'
        site = home / '.local/lib/python3.14/site-packages'
        site.mkdir(parents=True)
        marker = self.root / 'ambient-executed'
        code = f"from pathlib import Path; Path({str(marker)!r}).write_text('bad')\n"
        (site / 'usercustomize.py').write_text(code)
        (site / 'ambient.pth').write_text(
            f"import pathlib; pathlib.Path({str(marker)!r}).write_text('bad')\n"
        )
        ambient = self.root / 'ambient'
        ambient.mkdir()
        (ambient / 'sitecustomize.py').write_text(code)
        startup = self.root / 'startup.py'
        startup.write_text(code)
        (self.root / 'state').chmod(0o700)
        with (patch.dict(os.environ, {'HOME': str(home), 'PYTHONPATH': str(ambient),
                                     'PYTHONSTARTUP': str(startup), 'PYTHONHOME': str(ambient)}),
              patch.object(adapter.sys, 'executable', '/test/python3.13'),
              self.assertRaises(protocol.NativeControllerUnknown)):
            # Real helper imports its ordinary closure; invalid epoch refuses before native launch.
            adapter.run_owned_epoch(self.root / 'epoch', self.root / 'out', self.root / 'state',
                                    dependency_root=self.root, dependency_sha256='d' * 64,
                                    profile=NativeProfile(seconds=60),
                                    deadline=time.monotonic() + 60)
        self.assertFalse(marker.exists())

    def test_real_transport_children_are_reaped_fds_stable_and_env_is_explicit(self):
        original = subprocess.Popen
        before = len(os.listdir('/proc/self/fd'))
        children = []
        for wire, status in ((b'{"cleanup":"confirmed"}', 0), (b'{', 0),
                             (b'[]', 0), (b'x' * 65537, 0), (b'{}', 2)):
            def launch(command, *, wire=wire, status=status, **kw):
                self.assertEqual(command[:5], ['/usr/bin/python3', '-I', '-S', '-B', '-c'])
                self.assertNotIn('PYTHONPATH', kw['env'])
                self.assertNotIn('PYTHONSTARTUP', kw['env'])
                code = ('import base64,sys;from pathlib import Path;'
                        'Path(sys.argv[1]).write_bytes(base64.b64decode(sys.argv[2]));'
                        'sys.exit(int(sys.argv[3]))')
                child = original(['/usr/bin/python3', '-I', '-S', '-B', '-c', code,
                                  command[-1], base64.b64encode(wire).decode(), str(status)], **kw)
                children.append(child)
                return child
            (self.root / 'state').chmod(0o700)
            with patch.object(adapter.sys, 'executable', '/test/python3.13'), \
                    patch.object(adapter.subprocess, 'Popen', launch), \
                    self.assertRaises(protocol.NativeControllerUnknown):
                adapter.run_owned_epoch(self.root / 'epoch', self.root / 'out', self.root / 'state',
                                        dependency_root=self.root, dependency_sha256='d' * 64,
                                        profile=NativeProfile(seconds=60),
                                        deadline=time.monotonic() + 60)
            self.assertIsNotNone(children[-1].poll())
        self.assertEqual(before, len(os.listdir('/proc/self/fd')))


if __name__ == '__main__':
    unittest.main()
