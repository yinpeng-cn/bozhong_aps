"""Immutable rule lookups for one solver invocation."""
from itertools import combinations, product

from sqlalchemy import text


MATRIX_KEYS = ('c_from_tool_instance', 'c_to_tool_instance', 'c_from_product', 'c_to_product', 'c_resource_code')
MATRIX_MINUTES = ('n_changeover_minutes','n_change_mold_minutes','n_trial_minutes','n_cleaning_minutes','n_line_clear_minutes')


class TransitionLookup:
    def __init__(self, db):
        # Keep the SQL tie-breaking order, including NULL timestamps and DB collation.
        matrix_rows = db.execute(text("""select c_matrix_id,c_from_tool_instance,c_to_tool_instance,
            c_from_product,c_to_product,c_resource_code,n_changeover_minutes,n_change_mold_minutes,
            n_trial_minutes,n_cleaning_minutes,n_line_clear_minutes from t_mst_tooling_changeover_matrix
            order by d_source_update_time desc nulls last,c_matrix_id desc""")).mappings()
        self.matrix = {}
        self.matrix_resources = set()
        for rank, row in enumerate(matrix_rows):
            key = tuple(row[field] for field in MATRIX_KEYS)
            minutes = sum(float(row[field] or 0) for field in MATRIX_MINUTES)
            opening_minutes = sum(float(row[field] or 0) for field in MATRIX_MINUTES[2:])
            self.matrix.setdefault(key, (rank, minutes, row['c_matrix_id'], opening_minutes))
            self.matrix_resources.add(row['c_resource_code'])
        self.debug = {}
        if db.execute(text("select to_regclass('t_mst_device_debug_time')")).scalar():
            debug_rows = db.execute(text("""select c_debug_time_id,c_product_id,c_process_code,c_resource_code,
                n_debug_minutes from t_mst_device_debug_time where c_status='enabled'
                and (d_effective_time is null or d_effective_time<=now())
                order by d_effective_time desc nulls last,d_update_time desc""")).mappings()
            for row in debug_rows:
                key = (row['c_product_id'], row['c_process_code'], row['c_resource_code'])
                self.debug.setdefault(key, row)

    def matrix_minutes(self, before, after, from_product, to_product, resource, *, opening=False):
        if not self.matrix or (None not in self.matrix_resources and resource not in self.matrix_resources):
            return None, None
        best = None
        field = 3 if opening else 1
        for from_tool, to_tool in product(before or [None], after or [None]):
            values = (from_tool, to_tool, from_product, to_product, resource)
            present = [i for i,v in enumerate(values) if v is not None]
            for specificity in range(len(present), -1, -1):
                winner = None
                for positions in combinations(present, specificity):
                    key = tuple(value if i in positions else None for i,value in enumerate(values))
                    candidate = self.matrix.get(key)
                    if candidate and (winner is None or candidate[0] < winner[0]):
                        winner = candidate
                if winner is not None:
                    if best is None or winner[field] > best[field]:
                        best = winner
                    break
        return (max(0, int(best[field])), best[2]) if best else (None, None)

    def debug_row(self, product, process, resource):
        return self.debug.get((product, process, resource)) or self.debug.get((product, process, None))

    def has_matrix(self, resource):
        return resource in self.matrix_resources or None in self.matrix_resources
