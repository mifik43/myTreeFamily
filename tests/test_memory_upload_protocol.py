"""The audio upload is explicit about success/failure and never discards ambiguous commits."""
import io
from pathlib import Path
import wave
from unittest.mock import patch

from sqlalchemy.exc import SQLAlchemyError

from models import Activity, Memory, TreePermission, db
from test_edit_guard import edit_app, client


def wav():
    stream=io.BytesIO()
    with wave.open(stream,'wb') as sound:
        sound.setparams((1,2,8000,0,'NONE',''));sound.writeframes(b'\x00\x00'*800)
    stream.seek(0);return stream,'fixture.wav'


def payload(**changes):
    return {**dict(tree_context=1,person=1,title='Synthetic memory',description='Draft description'),**changes}


def test_progressive_upload_json_and_legacy_html(edit_app):
    owner=client(edit_app,1); path='/tree/audio'; headers={'Accept':'application/json'}
    bad=payload(recording=(io.BytesIO(b'invalid audio'),'broken.wav'))
    result=owner.post(path,data=bad,headers=headers)
    assert result.status_code==422 and result.json['saved'] is False
    assert 'Не удалось прочитать' in result.json['error']
    assert owner.post(path,data=payload(recording=(io.BytesIO(b'invalid'),'bad.wav'))).status_code==200
    with edit_app.app_context():
        assert Memory.query.count()==0 and Activity.query.filter_by(kind='files').count()==0
    assert not list(Path(edit_app.config['AUDIO_FOLDER']).glob('*'))
    result=owner.post(path,data=payload(recording=wav()),headers=headers)
    assert result.status_code==201 and result.json['saved'] is True and result.json['location']=='/tree/audio?person=1'
    with edit_app.app_context():
        item=Memory.query.one();assert item.title=='Synthetic memory' and item.person_id==1
        assert (Path(edit_app.config['AUDIO_FOLDER'])/item.filename).is_file()
        memory_id=item.id
    assert owner.get(f'/tree/audio/{memory_id}/file').status_code==200
    assert client(edit_app,2,tree=2).get(f'/tree/audio/{memory_id}/file').status_code==404


def test_limit_and_access_kept_in_audio_protocol(edit_app):
    owner=client(edit_app,1); editor=client(edit_app,2); path='/tree/audio'; headers={'Accept':'application/json'}
    edit_app.config['AUDIO_LIMIT']=512
    result=owner.post(path,data=payload(recording=wav()),headers=headers)
    assert result.status_code==413 and result.json['saved'] is False
    assert owner.post(path,data=payload(person=3,recording=wav()),headers=headers).status_code==404
    assert owner.post(path,data=payload(tree_context=2,recording=wav()),headers=headers).status_code==409
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).update({'role':'viewer'});db.session.commit()
    assert editor.post(path,data=payload(recording=wav()),headers=headers).status_code==403
    with edit_app.app_context():
        assert Memory.query.count()==0 and Activity.query.filter_by(kind='files').count()==0
    assert not list(Path(edit_app.config['AUDIO_FOLDER']).glob('*'))


def test_ambiguous_audio_commit_keeps_bytes(edit_app):
    owner=client(edit_app,1); path='/tree/audio'; headers={'Accept':'application/json'}
    assert owner.get(path).status_code==200
    original_commit=db.session.commit
    def committed_error():
        original_commit();raise SQLAlchemyError('synthetic ambiguous commit')
    with patch('memories.db.session.commit',side_effect=committed_error):
        response=owner.post(path,data=payload(recording=wav()),headers=headers)
    assert response.status_code==503 and 'saved' not in response.json
    with edit_app.app_context():
        item=Memory.query.one();assert (Path(edit_app.config['AUDIO_FOLDER'])/item.filename).is_file()
        assert Activity.query.filter_by(kind='files').count()==1


def test_failed_audio_commit_cleans_unreferenced_file(edit_app):
    owner=client(edit_app,1); path='/tree/audio'
    assert owner.get(path).status_code==200
    with patch('memories.db.session.commit',side_effect=SQLAlchemyError('synthetic rollback')):
        response=owner.post(path,data=payload(recording=wav()),headers={'Accept':'application/json'})
    assert response.status_code==503 and 'saved' not in response.json
    with edit_app.app_context():
        assert Memory.query.count()==0 and Activity.query.filter_by(kind='files').count()==0
    assert not list(Path(edit_app.config['AUDIO_FOLDER']).glob('*'))
