from __future__ import annotations

import html
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from plateshift import heights, paint  # noqa: E402
from plateshift.heights import Pause, Span  # noqa: E402

CUBE = ('<object id="{id}" type="model"><mesh><vertices>'
        '<vertex x="0" y="0" z="{lo}"/><vertex x="10" y="0" z="{lo}"/><vertex x="0" y="10" z="{lo}"/>'
        '<vertex x="0" y="0" z="{hi}"/></vertices><triangles>'
        '<triangle v1="0" v2="1" v3="2"{paint}/><triangle v1="0" v2="1" v3="3"{paint}/>'
        '</triangles></mesh></object>')


def model(objects: str, items: str) -> str:
    return f'<model><resources>{objects}</resources><build>{items}</build></model>'


class SpanTests(unittest.TestCase):
    def test_painted_and_unpainted_heights_dropped_to_the_bed(self):
        # object 1 sits 5 mm up (dropped to the bed); its top triangle is painted filament 3
        objects = (CUBE.format(id=1, lo=0, hi=10, paint="")
                   .replace('v3="3"/>', f'v3="3" paint_color="{paint.encode(3)}"/>'))
        xml = model(objects, '<item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 5"/>')
        found = heights.spans({"3D/3dmodel.model": xml}, "3D/3dmodel.model",
                              '<config><object id="1"><metadata key="extruder" value="2"/></object></config>', {})
        self.assertEqual(found[0][2], Span(0, 0))       # the flat bottom: unpainted, the object's filament
        self.assertEqual(found[0][3], Span(0, 10))

    def test_layer_changes_snap_to_the_real_layers(self):
        xml = model(CUBE.format(id=1, lo=0, hi=3, paint=""), '<item objectid="1"/>')
        events = {0: [{"top_z": "1.36", "type": "2", "extruder": "7"},
                      {"top_z": "1.44", "type": "2", "extruder": "2"}]}
        found = heights.spans({"m": xml}, "m", None, {}, events, layer_height=0.08, first_layer=0.2)
        # layers are 0.2, 0.28 ... 1.32, 1.40, 1.48: the change at 1.36 lands on 1.40
        self.assertAlmostEqual(found[0][1].high, 1.32)
        self.assertAlmostEqual(found[0][7].low, 1.32)
        self.assertAlmostEqual(found[0][7].high, 1.40)
        self.assertAlmostEqual(found[0][2].low, 1.40)
        self.assertAlmostEqual(found[0][2].high, 3)

    def test_modifiers_and_unprintable_items_dont_count(self):
        settings = ('<config><object id="1"><part id="2" subtype="modifier_part">'
                    '<metadata key="extruder" value="4"/></part></object></config>')
        main = model('<object id="1"><components><component objectid="2"/></components></object>',
                     '<item objectid="1"/><item objectid="1" printable="0"/>')
        part = model(CUBE.format(id=2, lo=0, hi=5, paint=""), "")
        found = heights.spans({"m": main + part}, "m", settings, {})
        self.assertNotIn(4, found.get(0, {}))


class PlanTests(unittest.TestCase):
    spans = {0: {1: Span(0, 2), 2: Span(2, 4), 3: Span(0, 4), 4: Span(4, 6)}}

    def test_swap_layout_shares_toolheads_where_heights_never_meet(self):
        self.assertEqual(heights.swap_merge(self.spans, [1, 2, 3, 4], 2), {1: 1, 3: 2, 2: 1, 4: 1})
        self.assertIsNone(heights.swap_merge(self.spans, [1, 2, 3, 4], 1))

    def test_only_alike_filaments_share(self):
        self.assertIsNone(heights.swap_merge(self.spans, [1, 2, 3, 4], 2, lambda a, b: False))

    def test_other_plates_count_too(self):
        spans = {0: {1: Span(0, 2), 2: Span(2, 4)}, 1: {1: Span(0, 4), 2: Span(0, 4)}}
        self.assertIsNone(heights.swap_merge(spans, [1, 2], 1))

    def test_pause_on_the_first_free_layer(self):
        found = heights.pauses(self.spans, {1: 1, 2: 1, 3: 2, 4: 1}, first=0.2, height=0.2)
        # layer 2.2 is the first whose middle (2.1) is above filament 1's top
        self.assertEqual([(p.z, p.toolhead, p.old, p.new) for p in found], [(2.2, 1, 1, 2), (4.2, 1, 2, 4)])

    def test_layers_with_a_range_of_thicker_ones(self):
        # a colour print's base: 0.2 mm layers to 0.8 mm, then the profile's 0.08 mm
        zs = heights.layers(0.2, 0.08, 1.2, ranges=[(0.0, 0.8, 0.2)])
        self.assertEqual(zs[:6], [0.2, 0.4, 0.6, 0.8, 0.88, 0.96])
        self.assertEqual(heights.layers(0.2, 0.2, 1.0), [0.2, 0.4, 0.6, 0.8, 1.0, 1.2])
        # a thin first layer: the range's last layer is cut short to end where the range does
        self.assertEqual(heights.layers(0.08, 0.08, 1.0, ranges=[(0.0, 0.8, 0.2)])[:6],
                         [0.08, 0.28, 0.48, 0.68, 0.8, 0.88])

    def test_pause_after_a_thicker_base(self):
        spans = {0: {5: Span(0.0, 0.8), 4: Span(0.8, 1.2), 1: Span(0.0, 1.2)}}
        found = heights.pauses(spans, {5: 4, 4: 4, 1: 1}, first=0.2, height=0.08, ranges=[(0.0, 0.8, 0.2)])
        self.assertEqual([(p.z, p.toolhead, p.old, p.new) for p in found], [(0.88, 4, 5, 4)])

    def test_reading_one_objects_layer_ranges(self):
        xml = ('<?xml version="1.0"?><objects><object id="1"><range min_z="0" max_z="0.8">'
               '<option opt_key="extruder">0</option><option opt_key="layer_height">0.2</option>'
               '</range></object></objects>')
        self.assertEqual(heights.layer_ranges(xml), {1: [(0.0, 0.8, 0.2)]})
        one = '<config><object id="3"><metadata key="name" value="a"/></object></config>'
        two = one + '<config><object id="4"></object></config>'
        self.assertEqual(heights.simple_ranges(one, {"Metadata/layer_config_ranges.xml": xml}),
                         [(0.0, 0.8, 0.2)])
        self.assertIsNone(heights.simple_ranges(two, {"Metadata/layer_config_ranges.xml": xml}))
        self.assertIsNone(heights.simple_ranges(one, {"Metadata/layer_config_ranges.xml": xml,
                                                      "Metadata/layer_heights_profile.txt": "x"}))

    def test_no_pause_where_colours_overlap(self):
        # 3 prints the whole height beside 1 and 2, so that toolhead just merges them
        self.assertEqual(heights.pauses(self.spans, {1: 1, 2: 1, 3: 1, 4: 2}, 0.2, 0.2), [])
        found = heights.pauses({0: {1: Span(0, 3), 2: Span(2, 4)}}, {1: 1, 2: 1}, 0.2, 0.2)
        self.assertEqual(found, [])

    def test_first_loaded(self):
        spans = {0: {1: Span(0, 2), 2: Span(2, 4)}, 1: {2: Span(0, 1)}}
        self.assertEqual(heights.first_loaded(spans, {1: 1, 2: 1}), {(0, 1): 1, (1, 1): 2})


class WriteTests(unittest.TestCase):
    def test_new_file_and_merged_pauses(self):
        found = [Pause(0, 2.2, 1, 1, 2), Pause(0, 2.2, 2, 3, 4)]
        xml = heights.add_pauses(None, found, "M25", lambda p: f"swap {p.toolhead}")
        self.assertEqual(xml.count('type="1"'), 1)
        self.assertIn('top_z="2.2" type="1" extruder="1" color="" extra="swap 1; swap 2" gcode="M25"', xml)
        self.assertIn('<mode value="MultiAsSingle"/>', xml)
        self.assertIn('<plate_info id="1"/>', xml)

    def test_pause_parks_over_the_tower(self):
        # after resuming, the printer goes back to where it paused: over the tower,
        # the fresh filament oozes there and not on the print
        found = [Pause(0, 2.05, 1, 1, 5), Pause(1, 3.0, 1, 1, 2)]
        xml = heights.add_pauses(None, found, "M25", lambda p: f"swap {p.toolhead}", {0: (25, 229.8)})
        events = heights.layer_events(xml)
        custom, plain = events[0][0], events[1][0]
        self.assertEqual(custom["type"], "4")
        self.assertEqual(html.unescape(custom["extra"]).splitlines(),
                         ["; PlateShift: swap 1", "G1 Z3.050 F600", "G1 X25.000 Y229.800 F12000", "M25",
                          "M83", "G1 E-1 F1800"])
        self.assertEqual(plain["type"], "1")   # no tower on that plate
        no_retract = heights.add_pauses(None, found[:1], "M25", lambda p: "x", {0: (1, 2)}, retract=0)
        self.assertNotIn("E-", heights.layer_events(no_retract)[0][0]["extra"])

    def test_existing_events_kept_in_height_order(self):
        old = ('<?xml version="1.0" encoding="utf-8"?>\n<custom_gcodes_per_layer>\n<plate>\n'
               '<plate_info id="2"/>\n<layer top_z="5" type="2" extruder="2" color="" extra="" gcode="tool_change"/>\n'
               '<mode value="MultiExtruder"/>\n</plate>\n</custom_gcodes_per_layer>\n')
        xml = heights.add_pauses(old, [Pause(1, 1.4, 1, 1, 3)], "PAUSE", lambda p: 'a "quote" & <b>')
        self.assertLess(xml.index('top_z="1.4"'), xml.index('top_z="5"'))
        self.assertIn("MultiExtruder", xml)
        self.assertIn("extra=\"a &quot;quote&quot; &amp; &lt;b&gt;\"", xml)
        self.assertEqual(heights.layer_events(xml)[1][0]["gcode"], "PAUSE")


class ToolheadPauseTests(unittest.TestCase):
    """the Creator 5's pauses: in its layer change and tool change g-code"""
    def setUp(self):
        self.layer, self.change = heights.toolhead_pauses(
            [Pause(0, 1.05, 4, 4, 5), Pause(1, 2.05, 4, 4, 5)], 0.2, lambda p: f"Swap toolhead {p.toolhead}\nto {{black}}",
            {0: (25, 229.8)})

    def test_asks_about_its_own_plate_toolhead_and_height(self):
        for text, attached in ((self.layer, "current_extruder"), (self.change, "next_extruder")):
            self.assertIn(f'{{if plate_number == "01" && {attached} == 3 && layer_z > 0.95}}{{if ps_swapped_0 == 0}}', text)
            self.assertIn(f'{{if plate_number == "02" && {attached} == 3 && layer_z > 1.95}}{{if ps_swapped_1 == 0}}', text)

    def test_pauses_once(self):
        # the first tool change comes before any layer: the variable isn't there yet, so it's only
        # looked at once the height is right (both slicers refuse the file otherwise)
        self.assertTrue(self.layer.startswith("{if layer_num == 0}{global ps_swapped_0 = 0}{global ps_swapped_1 = 0}{endif}"))
        for text in (self.layer, self.change):
            for n in (0, 1):
                self.assertEqual(text.count(f"{{global ps_swapped_{n} = 1}}"), 1)
            self.assertEqual(text.splitlines().count("PAUSE"), 2)
            self.assertNotIn("M25", text)      # the stock firmware ignores it in a file

    def test_the_change_picks_the_toolhead_up_hot_before_pausing(self):
        lines = self.change.splitlines()
        block = lines[:lines.index("PAUSE") + 1]
        self.assertLess(block.index("M104 S110 T{previous_extruder}"), block.index("T3"))
        self.assertLess(block.index("T3"), block.index("M109 S{nozzle_temperature[next_extruder]} T3"))
        self.assertNotIn("T3", self.layer.splitlines())     # already attached there

    def test_flushes_the_old_colour_and_comes_back_over_the_tower(self):
        for text in (self.layer, self.change):
            lines = text.splitlines()
            after = lines[lines.index("PAUSE"):]
            order = [after.index(x) for x in ("PAUSE", "C5_MOVE_TO_PURGE_BUCKET", "C5_TOOL_PURGE LENGTH=220",
                                              "C5_LEAVE_PURGE_BUCKET", "G1 X25.000 Y229.800 F12000")]
            self.assertEqual(order, sorted(order))
        # the layer's own start isn't on the tower: park there first, wipe there after
        first = self.layer.splitlines()
        self.assertLess(first.index("G1 X25.000 Y229.800 F12000"), first.index("PAUSE"))

    def test_leaves_the_filament_as_far_back_as_the_slicer_thinks_it_is(self):
        # flash studio pushes 2 mm in after a tool change, orcaslicer 3: each one's own number
        for text, back in ((self.layer, "retraction_length[current_extruder]"),
                           (self.change, "retract_length_toolchange[next_extruder]")):
            self.assertIn(f"G1 E-{{{back}}} F1800", text)
            self.assertIn(f"M83\nG1 E{{5 - {back}}} F1800", text)     # the purge ends 5 mm back

    def test_notes_cannot_break_the_g_code(self):
        for text in (self.layer, self.change):
            self.assertIn("; PlateShift: Swap toolhead 4 to (black)", text)

    def test_without_a_tower_it_still_pauses(self):
        layer, change = heights.toolhead_pauses([Pause(0, 1.05, 4, 4, 5)], 0.2, lambda p: "x", {})
        for text in (layer, change):
            self.assertIn("PAUSE", text.splitlines())
            self.assertNotIn("Y229.800", text)


class PaintStatesTests(unittest.TestCase):
    def test_fast_reader_agrees_with_the_decoder(self):
        rng = random.Random(4)

        def tree(depth=0):
            if depth > 5 or rng.random() < 0.35:
                return rng.choice([0, 1, 2, 3, 4, 7, 15, 16, 30])
            split = rng.randint(1, 3)
            return (split, rng.randint(0, 3), [tree(depth + 1) for _ in range(split + 1)])
        for _ in range(3000):
            t = tree()
            self.assertEqual(paint.states_of(paint.encode(t)), frozenset(paint.states(t)))

    def test_crafted_nesting_is_refused(self):
        with self.assertRaises(ValueError):
            paint.states_of("F" * 3000)


if __name__ == "__main__":
    unittest.main()
