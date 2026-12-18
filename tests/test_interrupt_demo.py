"""Check the downloadable replay without a ROS installation."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


class InterruptReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        html = (ROOT / 'demos/interrupt-lab/demo.html').read_text(encoding='utf-8')
        payload = html.split('<script type="application/json" id="measurements">', 1)[1]
        cls.groups = json.loads(payload.split('</script>', 1)[0])

    def test_profiles_and_percentiles(self):
        revision = json.loads((ROOT / 'config/upstream.json').read_text())['commit']
        self.assertEqual([g['meta']['poll_ms'] for g in self.groups], [25, 25, 5])
        for group in self.groups:
            self.assertEqual(group['meta']['transport'], 'AF_UNIX')
            self.assertEqual(group['meta']['revision'], revision)
            batch = group['rows'][4:104]
            self.assertEqual([r['scenario'] for r in batch], ['batch'] * 100)
            for metric, start, end in [
                ('trigger_to_ack_ms', 'trigger_ns', 'ack_ns'),
                ('trigger_to_cancel_ms', 'trigger_ns', 'cancel_ns'),
                ('cancel_to_stop_ms', 'cancel_ns', 'stop_ns'),
                ('stop_to_ack_ms', 'stop_ns', 'ack_ns'),
                ('terminal_ms', 'trigger_ns', 'terminal_ns'),
            ]:
                values = sorted((r[end] - r[start]) / 1e6 for r in batch)
                self.assertEqual(group['meta']['metrics'][metric],
                                 dict(p50=values[49], p95=values[94], maximum=values[-1]))

    def test_switch_and_stop_identity(self):
        for group in self.groups:
            rows = group['rows']
            self.assertEqual(len(rows), 105)
            self.assertLess(rows[0]['terminal_ns'], rows[1]['submitted_ns'])
            self.assertEqual(rows[-1]['scenario'], 'loss')
            for row in rows:
                self.assertNotIn('uuid', row)
                if row['scenario'] == 'complete':
                    continue
                sid = row['stop_id']
                expected = [f"100#01{sid:04x}ff{row['command']:08x}"]
                self.assertEqual(row['trigger_ns'], 0)
                self.assertLessEqual(row['cancel_ns'], row['stop_ns'])
                if row['scenario'] == 'loss':
                    self.assertNotIn('ack_ns', row)
                else:
                    expected.append(f'101#01{sid:04x}0003000000')
                    self.assertLess(row['executing_observed_ns'], 0)
                    self.assertLessEqual(row['stop_ns'], row['ack_ns'])
                    self.assertLessEqual(row['ack_ns'], row['terminal_ns'])
                    self.assertEqual(row['trigger_to_ack_ms'], row['ack_ns'] / 1e6)
                self.assertEqual(row['frames'], expected)

    def test_replay_uses_original_commands_and_masked_goal_ids(self):
        for group in self.groups:
            for row in group['rows']:
                self.assertRegex(row['goal_prefix'], r'^[0-9a-f]{8}$')
                self.assertLessEqual(row['submitted_ns'], row['dispatch_ns'])
                packet = f"01{row['command']:04x}"
                target = 0 if row['task'] == 'switch-B' else 42
                expected = [f'100#{packet}01{target:08x}']
                if row['scenario'] != 'loss':
                    self.assertLessEqual(row['dispatch_ns'], row['executing_observed_ns'])
                    expected += [f'101#{packet}0000000000', f'102#{packet}0000000000',
                                 f'102#{packet}0100000000']
                if row['scenario'] == 'complete':
                    expected.append(f'102#{packet}0200000000')
                self.assertEqual(row['packets'], expected)

    def test_architecture_matches_readme_asset(self):
        page = (ROOT / 'demos/interrupt-lab/demo.html').read_text(encoding='utf-8')
        svg = (ROOT / 'docs/architecture.svg').read_text(encoding='utf-8')
        self.assertIn(svg[svg.index('<title'):].strip(), page)
        self.assertEqual(len(set(re.findall(r'id="mod-(\w+)"', svg))), 9)
