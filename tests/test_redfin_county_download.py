"""County acquisition contract: immutable originals, safe discovery and validation."""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import io
import json
import zipfile

import pandas as pd
import pytest

from src.cleaning.redfin_county import COMMON_FIELDS, MEMBER_METRICS
from src.common.config import load_config
from src.common.io import append_csv, sha256_file
from src.geography.comparable_counties import COMPARABLE_COUNTIES
from src.ingestion import redfin_county_download as module


INDEX = {
    "housing_market": {"monthly": {"county": {"all": "housing_market/monthly/all_counties.csv"}}},
    "price_drops": {"monthly": {"county": {"all": "price_drops/monthly/all_counties.csv"}}},
}
INDEX_BYTES = json.dumps(INDEX, indent=2).encode()


def payloads():
    result = {module.PUBLIC_INDEX: INDEX_BYTES}
    for product, member in module.PRODUCT_MEMBERS.items():
        rows = []
        for fips, name in COMPARABLE_COUNTIES:
            row = dict(zip(COMMON_FIELDS, ["2026-12-08", "Monthly", "2026-11-01", "2026-11-30", "County", name+", CA", "false"]))
            row.update({metric[0]: "10" for metric in MEMBER_METRICS[member]})
            if member == "housing_market.csv":
                row["AVERAGE SALE TO LIST RATIO (%)"] = "98.5"
                row["ACTIVE LISTINGS"] = "9999"  # Distinct raw-only metric retained.
            rows.append(row)
        result[module.PUBLIC_BASE+INDEX[product]["monthly"]["county"]["all"]] = pd.DataFrame(rows).to_csv(index=False).encode()
    return result


class Response:
    status_code = 200
    def __init__(self, data, *, length_delta=0):
        self.data = data
        self.headers = {"Content-Length": str(len(data)+length_delta), "Content-Type": "text/csv"}
    def __enter__(self): return self
    def __exit__(self, *args): return None
    def iter_content(self, chunk_size):
        for offset in range(0,len(self.data),17):
            yield self.data[offset:offset+17]


@pytest.fixture
def project(tmp_path, monkeypatch):
    config = replace(load_config(), root=tmp_path)
    source = next(s for s in config.sources if s.source_id == module.SOURCE_ID)
    blobs = payloads()
    calls = []
    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): return None
        def get(self,url,**kwargs):
            calls.append((url,kwargs))
            return Response(blobs[url])
    monkeypatch.setattr(module.requests,"Session",Session)
    return config,source,blobs,calls


def test_official_bundle_preserves_every_provider_byte_and_provenance(project):
    config,source,blobs,calls=project
    record=module.download_redfin_county(config,source)
    path=config.root/record['relative_path']
    assert len(calls)==3
    assert all(c[1]['allow_redirects'] is False for c in calls)
    assert record['checksum_sha256']==sha256_file(path)
    assert record['source_schema_version']==module.SCHEMA_VERSION
    assert record['source_latest_observation']=='2026-11-30'
    assert record['data_vintage']=='2026-12-08'
    assert record['response_observation_count']==8*9
    with zipfile.ZipFile(path) as bundle:
        assert set(bundle.namelist())=={'housing_market.csv','price_drops.csv','index.json','manifest.json'}
        manifest=json.loads(bundle.read('manifest.json'))
        assert manifest['schema_version']==module.SCHEMA_VERSION
        for name,details in manifest['members'].items():
            original=blobs[details['download_url']]
            assert bundle.read(name)==original
            assert details['checksum_sha256']==hashlib.sha256(original).hexdigest()
            assert details['source_filename'] in {'all_counties.csv','index.json'}
            assert pd.to_datetime(details['retrieved_at'],utc=True).tz is not None


def test_same_day_cache_is_revalidated_and_force_preserves_prior_archive(project):
    config,source,_,calls=project
    first=module.download_redfin_county(config,source)
    old=config.root/first['relative_path'];old_bytes=old.read_bytes()
    cached=module.download_redfin_county(config,source)
    assert cached['download_status']=='reused_today'
    assert len(calls)==3
    forced=module.download_redfin_county(config,source,force=True)
    assert len(calls)==6
    assert forced['relative_path']!=first['relative_path']
    assert old.read_bytes()==old_bytes
    assert len(pd.read_csv(config.root/'metadata/raw_file_manifest.csv'))==2


def test_legacy_same_day_archive_never_satisfies_successor_cache(project):
    config,source,_,calls=project
    old=config.root/'data/raw/redfin/old.tsv.gz';old.parent.mkdir(parents=True);old.write_bytes(b'legacy bytes')
    append_csv(config.root/'metadata/raw_file_manifest.csv',[dict(source_id=module.SOURCE_ID,
        retrieval_method=module.RETRIEVAL_METHOD,retrieved_at=datetime.now(timezone.utc).isoformat(),
        source_schema_version='legacy',relative_path=old.relative_to(config.root).as_posix(),checksum_sha256=sha256_file(old))])
    record=module.download_redfin_county(config,source)
    assert len(calls)==3 and record['source_schema_version']==module.SCHEMA_VERSION
    assert old.read_bytes()==b'legacy bytes'


@pytest.mark.parametrize('relative',[
    '../other.csv','housing_market/monthly/../../other.csv','https://example.org/all.csv',
    'housing_market/monthly/all.csv?secret=1','housing_market/monthly/%2e%2e/all.csv',
    'housing_market/monthly/all.csv#fragment','price_drops/monthly/all.csv',
])
def test_public_index_rejects_paths_outside_exact_product(relative):
    index=json.loads(INDEX_BYTES)
    index['housing_market']['monthly']['county']['all']=relative
    with pytest.raises(ValueError):module.published_county_urls(index)


def test_incomplete_source_product_is_not_archived(project,monkeypatch):
    config,source,blobs,_=project
    class Session:
        def __enter__(self):return self
        def __exit__(self,*args):return None
        def get(self,url,**kwargs):return Response(blobs[url],length_delta=1)
    monkeypatch.setattr(module.requests,'Session',Session)
    with pytest.raises(ValueError,match='Incomplete'):
        module.download_redfin_county(config,source)
    assert not (config.root/'metadata/raw_file_manifest.csv').exists()
    assert list((config.root/'data/raw/redfin').iterdir())==[]


def test_unreviewed_seasonal_flags_stop_before_publication(project):
    config,source,blobs,_=project
    url=module.PUBLIC_BASE+'housing_market/monthly/all_counties.csv'
    frame=pd.read_csv(io.BytesIO(blobs[url]),dtype=str)
    frame['IS SEASONALLY ADJUSTED']=''
    blobs[url]=frame.to_csv(index=False).encode()
    with pytest.raises(ValueError,match='seasonal-adjustment'):
        module.download_redfin_county(config,source)
    assert not (config.root/'metadata/raw_file_manifest.csv').exists()
    assert list((config.root/'data/raw/redfin').iterdir())==[]


def test_changed_archive_checksum_is_not_silently_reused(project):
    config,source,_,calls=project
    record=module.download_redfin_county(config,source)
    path=config.root/record['relative_path']
    with path.open('ab') as stream:stream.write(b'fixture corruption')
    with pytest.raises(ValueError,match='checksum changed'):
        module.download_redfin_county(config,source)
    assert len(calls)==3


def test_publication_never_replaces_existing_destination(tmp_path):
    partial=tmp_path/'pending.part';destination=tmp_path/'accepted.zip'
    partial.write_bytes(b'new');destination.write_bytes(b'accepted immutable bytes')
    with pytest.raises(FileExistsError):module._publish_no_replace(partial,destination)
    assert partial.read_bytes()==b'new'
    assert destination.read_bytes()==b'accepted immutable bytes'


def test_wrong_source_identity_is_rejected_before_network(project):
    config,source,_,calls=project
    with pytest.raises(ValueError,match='only redfin_county'):
        module.download_redfin_county(config,replace(source,source_id='redfin_zip_monthly'))
    assert calls==[]
