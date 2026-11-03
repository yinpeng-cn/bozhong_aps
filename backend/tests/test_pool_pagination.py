"""Execute the real paging, table hydration and pager event handlers offline."""
import subprocess
from pathlib import Path


def test_pool_navigation_requests_only_the_target_page_and_ignores_stale_responses():
    root = Path(__file__).parents[2]
    completed = subprocess.run(['node', 'backend/tests/js/pool_pagination.cjs'], cwd=root, capture_output=True, text=True, check=True)
    assert '"pagination":"passed"' in completed.stdout
