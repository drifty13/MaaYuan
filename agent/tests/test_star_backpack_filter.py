"""Regression coverage for the filter render and filtered inventory boundaries."""
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom.action.star_full_local_ocr_shadow import FullShadowSession, StarScanLocal
from star_fixture_inputs import synthetic_page
from utils.star_backpack_filter import filter_selection, filtered_top_fits_in_view
from utils.star_four_row_inventory import PositionInventory


class FilterTests(TestCase):
    def test_loading_panel_is_distinct_from_a_ready_unfiltered_panel(self):
        image = np.full((1280, 720, 3), 20, np.uint8)
        image[409:836, 31:689] = 228
        self.assertIsNone(filter_selection(image))
        image[734:762, 425:454] = (106, 74, 77)
        self.assertIsNone(filter_selection(image))
        for x, y, color in ((117, 562, (255, 255, 255)), (322, 562, (69, 255, 127)),
                            (527, 562, (255, 185, 49)), (117, 638, (255, 78, 164)),
                            (322, 638, (64, 151, 255))):
            image[y-5:y+5, x-5:x+5] = color
        self.assertEqual(filter_selection(image), frozenset())
        image[625:651, 345:366] = (148, 196, 235)
        self.assertEqual(filter_selection(image), frozenset({'orange'}))
        image[625:651, 141:157] = (148, 196, 235)
        self.assertEqual(filter_selection(image), frozenset({'purple', 'orange'}))

    def test_short_top_confirms_empty_or_one_card_and_rejects_unaccounted_content(self):
        page, _ = synthetic_page(first=357, lengths=(1,))
        image = np.full((1280, 720, 3), 55, np.uint8)
        self.assertTrue(filtered_top_fits_in_view(image, {**page['geometry'], 'cards': []}))
        image[330:384, 91:147] = 215
        self.assertTrue(filtered_top_fits_in_view(image, page['geometry']))
        with self.assertRaisesRegex(RuntimeError, 'unaccounted'):
            filtered_top_fits_in_view(image, {**page['geometry'], 'cards': []})
        shifted, _ = synthetic_page(first=325, lengths=(1,))
        with self.assertRaisesRegex(RuntimeError, 'first row'):
            filtered_top_fits_in_view(image, shifted['geometry'])

    def test_filtered_tail_uses_only_viable_slots_and_leaves_ambiguous_offsets_unmerged(self):
        owner = SimpleNamespace(orange_only=True, sections={}, bag={'complete': True, 'currentCount': 30})
        inventory = PositionInventory('main')
        inventory.accept_initial(synthetic_page()[0])
        tail = synthetic_page(4, 433, (4, 4, 4, 2))[0]
        summary = {}
        self.assertIsNone(FullShadowSession._select_terminal_offset(owner, summary, inventory, tail, [3, 4]))
        self.assertIsNone(inventory.pending_terminal)
        self.assertEqual(len(inventory.items), 16)
        self.assertEqual(summary['terminal_selection']['basis'], 'filtered_slot_coverage')
        self.assertEqual(FullShadowSession._select_terminal_offset(owner, summary, inventory, tail, [4]), 4)

    def test_ambiguous_filtered_tail_passes_through_verified_recovery(self):
        image = object()
        inventory = Mock()
        owner = SimpleNamespace(orange_only=True, inventories={'main': inventory}, section='main',
                                swipe_capture=Mock(return_value=(image, {})), recognize=Mock(),
                                recover_position=Mock(return_value=('new', 'page', 'plan')))
        stop = {'state': 'NO_MOVE_CANDIDATE'}
        page = {'sourceImageId': 'tail'}
        plan = {'touch_length_px': 120}
        stats = {'bottom_attempts': 0, 'bottom_resumes': 0, 'terminal_selection': {'candidates': [3, 4]}}
        choices = {'row_offsets': [3, 4]}
        with (patch.object(FullShadowSession, '_observe_terminal_probe', return_value=(stop, page)),
              patch('custom.action.star_full_local_ocr_shadow.classify_boundary', return_value=stop),
              patch.object(FullShadowSession, '_select_terminal_offset', return_value=None)):
            result = FullShadowSession._confirm_terminal_candidates(owner, stats, image, image, plan, page, choices)
        self.assertEqual(result, ('new', 'page', 'plan'))
        owner.recover_position.assert_called_once_with(stats, inventory, page, image, image, plan, reanchor=True)
        inventory.merge_terminal.assert_not_called()

    def test_orange_scan_reads_experience_after_reset_and_does_not_reopen_filter_on_tab_switch(self):
        session = self.orange_session()
        FullShadowSession.scan_orange(session)

        stages = {'quality_filter.apply_orange', 'scan', 'switch', 'quality_filter.restore', 'read_experience'}
        self.assertEqual([step for step in session.mock_calls if step[0] in stages], [
            call.quality_filter.apply_orange(), call.scan('main', 'main'),
            call.switch('support'), call.scan('support', 'support'),
            call.quality_filter.restore(), call.read_experience(),
        ])
        self.assertTrue(session.filter_checks['restore']['complete'])
        session.quality_filter.verify_orange.assert_not_called()

    def test_unconfirmed_filter_reset_keeps_the_scanned_sections_and_skips_experience(self):
        session = self.orange_session()
        session.quality_filter.restore.side_effect = RuntimeError('reset timed out')
        with self.assertRaisesRegex(RuntimeError, 'filter reset unconfirmed'):
            FullShadowSession.scan_orange(session)

        self.assertEqual(session.scan.call_args_list, [call('main', 'main'), call('support', 'support')])
        self.assertFalse(session.filter_checks['restore']['complete'])
        session.read_experience.assert_not_called()

    @staticmethod
    def orange_session():
        session = Mock()
        session.context.tasker.stopping = False
        session.defer_capture_writes.side_effect = nullcontext
        session.quality_filter.restore_required = True
        session.filter_checks = {}
        session.last_capture = {'file': 'test.png'}
        session.read_bag.return_value = 'main'
        session.switch.return_value = 'support'
        session.experience = {'complete': True}
        return session

    def test_reusable_action_routes_scopes_to_separate_local_output(self):
        context = object()
        action = StarScanLocal()
        for scope, parameter in (('full', ''), ('orange', '{"scope":"orange"}')):
            with self.subTest(scope=scope), patch('custom.action.star_full_local_ocr_shadow.FullShadowSession') as session:
                session.return_value.execute.return_value = True
                self.assertTrue(action.run(context, SimpleNamespace(custom_action_param=parameter)))
                session.assert_called_once_with(context, {'shadow': True, 'output': f'debug/star-local-scan/{scope}'},
                                                orange_only=(scope == 'orange'))
