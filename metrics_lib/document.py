from html.parser import HTMLParser
from .core import number

class Document(HTMLParser):

    def __init__(self):
        super().__init__()
        self.text, self.rows, self.links, self.prices = ([], [], [], [])
        self.row = None
        self.cell = None
        self.cell_class = ''
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ('script', 'style'):
            self.skip += 1
        if tag == 'a' and attrs.get('href'):
            self.links.append(attrs['href'])
        if tag == 'tr':
            self.row = []
        if tag in ('td', 'th'):
            self.cell = []
            self.cell_class = attrs.get('class', '')

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.text.append(data.strip())
            if self.cell is not None:
                self.cell.append(data.strip())

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = max(0, self.skip - 1)
        if tag in ('td', 'th') and self.cell is not None:
            value = ' '.join(self.cell)
            if self.row is not None:
                self.row.append(value)
            if 'supply-total-price' in self.cell_class.split():
                self.prices.append(number(value))
            self.cell = None
        if tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
