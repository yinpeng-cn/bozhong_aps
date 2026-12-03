"""Query parameters shared by the two public read-only feeds."""
from dataclasses import dataclass
from typing import Annotated

from fastapi import Query


@dataclass
class PublicPage:
    page: Annotated[int, Query(ge=1, le=2147483647, description='页码，从 1 开始')] = 1
    page_size: Annotated[int, Query(ge=1, le=100, description='每页记录数')] = 20
    search: Annotated[str, Query(max_length=200, description='不区分大小写的子串搜索')] = ''

    def sql_filter(self, *columns):
        keyword = self.search.strip()
        if not keyword:
            return 'true', {}
        # Column expressions come from the endpoint. LIKE metacharacters in user input are literal.
        escaped = keyword.replace('!', '!!').replace('%', '!%').replace('_', '!_')
        return '(' + ' or '.join(f"{column} ilike :keyword escape '!'" for column in columns) + ')', {
            'keyword': f'%{escaped}%'
        }

    def bounds(self):
        return {'limit': self.page_size, 'offset': (self.page - 1) * self.page_size}

    def metadata(self, total):
        return {'page': self.page, 'pageSize': self.page_size, 'total': total,
                'totalPages': (total + self.page_size - 1) // self.page_size}
