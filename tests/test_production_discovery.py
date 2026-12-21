"""Static UI contracts for native disclosures; no app import/network/data writes."""
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Element:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children = []
        self.parts = []

    @property
    def text(self):
        return ' '.join(self.parts + [child.text for child in self.children])

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class Document(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.root = Element()
        self.stack = [self.root]
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        node = Element(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in ('input', 'meta', 'link', 'br', 'hr', 'img'):
            self.stack.append(node)

    def handle_endtag(self, tag):
        if any(node.tag == tag for node in self.stack):
            while self.stack.pop().tag != tag:
                pass

    def handle_data(self, text):
        if text.strip():
            self.stack[-1].parts.append(text.strip())

    def by_id(self, value):
        return next(node for node in self.root.walk() if node.attrs.get('id') == value)


def document():
    return Document((ROOT / 'app/static/index.html').read_text())


def test_worker_discovery_precedes_filters_entry_and_report():
    doc = document()
    nodes = list(doc.by_id('page-production').walk())
    worker = doc.by_id('production-workers-panel')
    assert nodes.index(worker) < nodes.index(doc.by_id('production-filter'))
    assert nodes.index(worker) < nodes.index(doc.by_id('production-entry-panel'))
    summary = worker.children[0]
    assert summary.tag == 'summary'
    assert 'Daftar operator produksi' in summary.text and 'Tambah / ubah operator' in summary.text
    assert 'open' not in worker.attrs
    assert 'data-production-admin' in worker.attrs and 'hidden' in worker.attrs


def test_worker_form_first_and_optional_identity_guidance_after_it():
    doc = document()
    nodes = list(doc.by_id('production-workers-panel').walk())
    help_node = doc.by_id('production-worker-help')
    assert help_node.tag == 'details' and 'open' not in help_node.attrs
    assert nodes.index(doc.by_id('production-worker-form')) < nodes.index(help_node)
    assert all(term in help_node.text for term in ('pelapor', 'laporan lama', 'pembeda', 'Telegram', 'website'))


def test_secondary_guidance_is_native_and_calculation_boundaries_remain():
    doc = document()
    for name in ('production-calculation-help', 'production-telegram-help', 'production-connection-help', 'production-reporter-help'):
        node = doc.by_id(name)
        assert node.tag == 'details' and node.children[0].tag == 'summary'
        assert 'open' not in node.attrs
    calculation = doc.by_id('production-calculation-help')
    assert any(node.tag == 'li' for node in calculation.walk())
    assert all(term in calculation.text for term in ('total', 'bukan rata-rata', '0 kg', 'belum', 'parsial', 'reset', 'estimasi', 'Tarif'))
    page = doc.by_id('page-production')
    assert all(term in page.text for term in ('seluruh pabrik', 'bukan total biaya produksi', 'pelet', 'baik'))
    telegram = doc.by_id('production-telegram-help').text
    assert all(term in telegram for term in ('shift yang berjalan', 'pesan kg pertama', 'sementara sampai shift selesai', 'Pengaturan shift', 'input tetap per jam', 'tanggal awal dan akhir', '/periode', '/batal', '/id', 'reject', 'pribadi'))
    reporter = doc.by_id('production-reporter-help').text
    assert all(term in reporter for term in ('Hubungkan ID Telegram', 'operator yang benar', '/start', 'otomatis'))


def test_existing_form_contracts_remain_unique_labeled_and_no_new_scripts():
    doc = document()
    nodes = list(doc.root.walk())
    ids = [node.attrs['id'] for node in nodes if 'id' in node.attrs]
    assert len(ids) == len(set(ids))
    for node in nodes:
        if node.tag == 'label' and 'for' in node.attrs:
            assert node.attrs['for'] in ids
        if node.tag == 'form':
            assert not any(child.tag == 'form' for child in list(node.walk())[1:])
        if node.tag == 'summary':
            assert not any(child.tag in ('a', 'button', 'input', 'select') for child in list(node.walk())[1:])
    for name in ('production-worker-form', 'production-entry', 'production-reporter-form', 'production-config-form'):
        assert doc.by_id(name).tag == 'form'
    assert doc.by_id('production-entry-panel').tag == 'article'
    assert not any(n.tag == 'summary' for n in doc.by_id('production-entry-panel').children)
    assert 'open' not in doc.by_id('production-settings').attrs
    assert 'open' not in doc.by_id('production-audit-panel').attrs
    page = doc.by_id('page-production')
    assert all(node.tag != 'script' for node in page.walk())
    assert not any(key.startswith('on') for node in page.walk() for key in node.attrs)


def test_empty_worker_hint_does_not_point_below_after_reordering():
    script = (ROOT / 'app/static/production.js').read_text()
    assert 'Buka Daftar operator produksi di bawah' not in script


def test_chevron_not_ambiguous_plus_minus_and_focus_visible():
    css = (ROOT / 'app/static/production.css').read_text()
    assert "content:'+'" not in css and "content:'−'" not in css
    assert 'rotate(45deg)' in css and 'rotate(225deg)' in css
    assert ':focus-visible' in css and '[open] > summary::after' in css
