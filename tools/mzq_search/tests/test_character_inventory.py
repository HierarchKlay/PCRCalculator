import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mzq_search.character_inventory import export


class CharacterInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.db = self.folder/"master.db"
        with sqlite3.connect(self.db) as con:
            con.executescript("""
                CREATE TABLE unit_data(unit_id INTEGER PRIMARY KEY, unit_name TEXT, start_time TEXT, end_time TEXT);
                INSERT INTO unit_data VALUES
                    (1,'owned limited','2020/05/01 00:00:00','2020/05/15 23:59:59'),
                    (2,'helper','2018/05/01 00:00:00','2099/12/31 23:59:59'),
                    (3,'future','2030/05/02 00:00:00','2099/12/31 23:59:59'),
                    (4,'event only','2024/05/01 11:00:00','2099/12/31 23:59:59'),
                    (5,'unknown start','',NULL);
                CREATE TABLE unlock_unit_condition(unit_id INTEGER);
                INSERT INTO unlock_unit_condition VALUES (1),(3),(5);
                CREATE TABLE hatsune_unlock_unit_condition(unit_id INTEGER);
                INSERT INTO hatsune_unlock_unit_condition VALUES (4);
                CREATE TABLE unit_skill_data(unit_id INTEGER,union_burst INTEGER);
                INSERT INTO unit_skill_data VALUES (1,10),(2,20),(4,40);
                CREATE TABLE skill_data(skill_id INTEGER,action_1 INTEGER,depend_action_1 INTEGER);
                INSERT INTO skill_data VALUES (10,100,0),(11,101,4),(20,200,0),(40,999,0);
                CREATE TABLE skill_action(action_id INTEGER,action_type INTEGER,action_detail_2 INTEGER,action_value_1 REAL);
                INSERT INTO skill_action VALUES (100,15,2,13.25),(101,10,1,17.5),(200,4,2,0.5);
                CREATE TABLE unit_skill_data_rf (skill_id INTEGER,rf_skill_id INTEGER,min_lv INTEGER,max_lv INTEGER);
                INSERT INTO unit_skill_data_rf VALUES (10,11,301,-1);
                CREATE TABLE unit_attack_pattern(unit_id INTEGER,pattern_id INTEGER,loop_start INTEGER,loop_end INTEGER,atk_pattern_1 INTEGER);
                INSERT INTO unit_attack_pattern VALUES (1,701,1,1,1002),(2,702,1,1,1001);
                CREATE TABLE unit_rarity(unit_id INTEGER,rarity INTEGER);
                INSERT INTO unit_rarity VALUES (1,3);
                CREATE TABLE unit_promotion(unit_id INTEGER,promotion_level INTEGER);
                INSERT INTO unit_promotion VALUES (1,1),(1,2);
            """)

    def test_card_graph_unlock_boundaries_and_unresolved_links(self):
        output = self.folder/"new"
        facts = export(self.db, output, "2024-05-01", "demo", "local-version")
        rows = [json.loads(line) for line in (output/"demo_units.jsonl").read_text().splitlines()]
        self.assertEqual([r["unit_id"] for r in rows], [1, 4])
        self.assertEqual(rows[0]["max_rank"], 2)
        self.assertEqual(rows[1]["roster_basis"]["event_unlock_tables"], ["hatsune_unlock_unit_condition"])
        skill = rows[0]["skills"][0]
        self.assertEqual(skill["actions"][0]["action"]["action_value_1"], 13.25)
        rf = skill["rf_variants"][0]
        self.assertEqual((rf["skill_id"], rf["rf_skill_id"], rf["min_lv"], rf["actions"][0]["depend_action"]), (10, 11, 301, 4))
        helper = json.loads((output/"demo_summon_skills.json").read_text())[0]
        self.assertEqual((helper["unit_id"],helper["referenced_by"][0]["unit_id"]), (2,1))
        self.assertEqual(facts["missing_action_references"], [999])
        self.assertIn("unit_talent",facts["missing_optional_tables"])
        self.assertEqual([r["unit_id"] for r in facts["unparsed_start_times"]], [5])
        self.assertEqual([r["unit_id"] for r in facts["future"]], [3])
        self.assertEqual(facts["units_without_patterns"], [4])
        with self.assertRaises(ValueError):
            export(self.db, output, "2024-01-01")

    def test_source_and_output_are_protected(self):
        snapshot = self.db.read_bytes()
        with self.assertRaises(ValueError):
            export(self.db, self.db, "2024-05-01")
        with self.assertRaises(ValueError):
            export(self.db, self.folder/"new", "2024-05-01", "../demo")
        self.assertEqual(self.db.read_bytes(), snapshot)
        self.assertFalse((self.folder/"new").exists())

    def test_failed_export_never_publishes_partial_inventory(self):
        output = self.folder/"new"
        with sqlite3.connect(self.db) as con:
            con.execute("DROP TABLE unit_attack_pattern")
        with self.assertRaisesRegex(ValueError,"unit_attack_pattern"):
            export(self.db,output,"2024-05-01")
        self.assertFalse(output.exists())
