"""Pure Unicode/source coverage and exact resource boundaries."""
import pytest
from pydantic import ValidationError
from app.chunking.config import ChunkSettings
from app.chunking.errors import ChunkError
from app.chunking.splitter import Page, split_pages, fingerprint, config_fingerprint


def settings(**kw):
    return ChunkSettings(_env_file=None, **kw)


@pytest.mark.parametrize("text", ["English words " * 3, "中文切分测试" * 4, "中文 mixed text", "😀𠀀𝄞", "e\u0301a\u0308", "a\t b\n c\n", "", " \t\n", " a  b "])
@pytest.mark.parametrize("size,overlap", [(1,0),(4,0),(4,3),(10,2),(1000,150)])
def test_windows_preserve_unicode_offsets_and_all_nonblank_characters(text, size, overlap):
    pages = (Page(1,text),Page(2," \t\n"),Page(3,text))
    cfg = settings(chunk_size=size,chunk_overlap=overlap)
    chunks = split_pages(pages,cfg)
    assert chunks == split_pages(pages,cfg)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert [(c.page_number,c.start_offset) for c in chunks] == sorted((c.page_number,c.start_offset) for c in chunks)
    for page in pages:
        own = [c for c in chunks if c.page_number==page.page_number]
        covered = set()
        for chunk in own:
            assert 0 <= chunk.start_offset < chunk.end_offset <= len(page.text)
            assert chunk.text == page.text[chunk.start_offset:chunk.end_offset]
            assert chunk.text.strip()
            covered.update(range(chunk.start_offset,chunk.end_offset))
        assert all(i in covered for i,char in enumerate(page.text) if not char.isspace())
        assert len([c for c in own if c.end_offset==len(page.text)]) <= 1


@pytest.mark.parametrize("length,expected", [(0,[]),(3,[(0,3)]),(4,[(0,4)]),(5,[(0,4),(3,5)]),(7,[(0,4),(3,7)]),(8,[(0,4),(3,7),(6,8)])])
def test_exact_page_end_and_short_tail(length,expected):
    assert [(c.start_offset,c.end_offset) for c in split_pages([Page(1,"x"*length)],settings(chunk_size=4,chunk_overlap=1))]==expected


@pytest.mark.parametrize("kw", [dict(chunk_size=0),dict(chunk_size=20001),dict(chunk_overlap=-1),dict(chunk_size=4,chunk_overlap=4),dict(chunk_size=4,chunk_overlap=5),dict(max_pages=10001),dict(max_page_chars=1000001),dict(max_total_chars=5000001),dict(max_chunks=50001),dict(max_chunk_chars=10000001),dict(max_response_bytes=1048577),dict(max_response_bytes=1023),dict(chunk_size=True),dict(max_page_chars=3,max_total_chars=2)])
def test_invalid_settings(kw):
    with pytest.raises(ValidationError):settings(**kw)


@pytest.mark.parametrize("kw,pages", [
    (dict(max_pages=1),[Page(1,"a"),Page(2,"b")]),
    (dict(max_page_chars=2),[Page(1,"abc")]),
    (dict(max_page_chars=2,max_total_chars=2),[Page(1,"ab"),Page(2,"c")]),
    (dict(chunk_size=1,chunk_overlap=0,max_chunks=2),[Page(1,"abc")]),
    (dict(chunk_size=2,chunk_overlap=1,max_chunk_chars=3),[Page(1,"abc")]),
])
def test_resource_limits_fail_without_returning_partial_output(kw,pages):
    with pytest.raises(ChunkError) as e:split_pages(pages,settings(**kw))
    assert e.value.status==413


def test_limits_are_inclusive_and_fingerprints_unambiguous():
    cfg=settings(chunk_size=2,chunk_overlap=0,max_pages=2,max_page_chars=2,max_total_chars=4,max_chunks=2,max_chunk_chars=4)
    assert len(split_pages([Page(1,"ab"),Page(2,"cd")],cfg))==2
    assert fingerprint([1,"23"])!=fingerprint([12,"3"])
    assert config_fingerprint(cfg)==config_fingerprint(cfg)
    assert config_fingerprint(cfg)!=config_fingerprint(settings())
    with pytest.raises(ChunkError):split_pages([Page(2,"a"),Page(1,"b")],cfg)


def test_server_environment_configuration(monkeypatch):
    monkeypatch.setenv("PAPERPILOT_CHUNK_CHUNK_SIZE","2000")
    assert settings().chunk_size==2000


def test_overlapping_blank_prefix_cannot_create_unbounded_work():
    cfg=settings(chunk_size=20000,chunk_overlap=19999,max_page_chars=1000000)
    with pytest.raises(ChunkError) as error:
        split_pages([Page(1," "*99999+"x")],cfg)
    assert error.value.status==413
    assert split_pages([Page(1," "*100000)],cfg)==()


def test_scan_budget_includes_exact_boundary():
    cfg=settings(chunk_size=20000,chunk_overlap=19999)
    assert len(split_pages([Page(1," "*20998+"x")],cfg))==1
    with pytest.raises(ChunkError):split_pages([Page(1," "*20999+"x")],cfg)


def test_absolute_configuration_ceilings_are_accepted():
    cfg=settings(chunk_size=20000,chunk_overlap=19999,max_pages=10000,max_page_chars=1000000,
        max_total_chars=5000000,max_chunks=50000,max_chunk_chars=10000000,max_response_bytes=1048576)
    assert cfg.max_chunks==50000
