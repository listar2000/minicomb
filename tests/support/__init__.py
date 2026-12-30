"""What the core suite uses in place of the outside world. Start with `World` in `world.py`."""

import pytest

# So that a failed `assert` in them shows its values, as in a test module.
pytest.register_assert_rewrite("tests.support.twice", "tests.support.history_rules", "tests.support.random_history")
