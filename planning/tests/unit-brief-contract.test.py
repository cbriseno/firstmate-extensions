#!/usr/bin/env python3
"""Guard the planning adapters' shared dispatch contract."""
from pathlib import Path
import unittest

SKILLS = Path(__file__).resolve().parents[1] / 'skills'


class UnitBriefContract(unittest.TestCase):
    def test_each_adapter_carries_dispatch_and_integration_contract(self):
        for name in ('firstmate-planning', 'planning-firstmate-work', 'reviewing-firstmate-plan'):
            with self.subTest(skill=name):
                content = (SKILLS / name / 'SKILL.md').read_text()
                for term in ('## Failing tests', '## Files', '## Done criterion',
                             'Dispatch category: scoped', 'class', 'one worker per unit',
                             'no separate tester worker', 'disjoint files', 'fixed contracts',
                             'rebase', 'gates', 'merge'):
                    self.assertIn(term, content)


    def test_each_adapter_requires_safe_brief_boundaries_and_verified_facts(self):
        for name in ('firstmate-planning', 'planning-firstmate-work', 'reviewing-firstmate-plan'):
            with self.subTest(skill=name):
                content = (SKILLS / name / 'SKILL.md').read_text()
                for term in ('standalone file or block', 'no nested triple fences',
                             'test names, functions, or line numbers',
                             'unresolved evidence'):
                    self.assertIn(term, content)


if __name__ == '__main__':
    unittest.main()
