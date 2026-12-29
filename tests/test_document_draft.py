"""Document upload/validation errors must retain the user's chosen links and visibility."""
import io
import re
from pathlib import Path

from PIL import Image

from models import Activity, Document, db
from test_edit_guard import edit_app, client


def data(**changes):
    return {**dict(tree_context=1,title='Draft document',category='archive',description='Draft description',
                  date='2001-02-03',source='Synthetic archive',visibility='tree',person_ids=['1','2']), **changes}


def png():
    stream=io.BytesIO();Image.new('RGB',(16,16),'green').save(stream,'PNG');stream.seek(0)
    return stream,'scan.png'


def selected_people(page):
    return set(re.findall(r'name="person_ids" value="(\d+)"\s+checked', page))


def selected_visibility(page):
    return re.findall(r'<option value="(private|tree)"\s+selected',page)


def test_invalid_upload_keeps_people_and_scope(edit_app):
    owner=client(edit_app,1)
    response=owner.post('/tree/documents/new?person=1',data=data(file=(io.BytesIO(b'invalid'),'bad.png')))
    assert response.status_code==200 and 'Проверьте формат файла' in response.text
    assert selected_people(response.text)=={'1','2'}
    assert selected_visibility(response.text)==['tree']
    assert 'Draft document' in response.text and 'Synthetic archive' in response.text
    assert 'Выберите файл заново' in response.text
    with edit_app.app_context():
        assert Document.query.count()==0 and Activity.query.filter_by(tree_id=1,kind='files').count()==0
    assert not list(Path(edit_app.config['DOCUMENT_FOLDER']).glob('*'))
    assert owner.post('/tree/documents/new',data=data(file=png())).status_code==302
    with edit_app.app_context():
        doc=Document.query.one();assert {person.id for person in doc.people}=={1,2} and not doc.private


def test_validation_error_preserves_private_choice_and_empty_selection(edit_app):
    owner=client(edit_app,1);editor=client(edit_app,2)
    assert owner.post('/tree/documents/new',data=data(file=png())).status_code==302
    with edit_app.app_context():
        doc_id=Document.query.one().id
    path=f'/tree/documents/{doc_id}/edit'
    response=owner.post(path,data=data(title='',visibility='private',person_ids=[]))
    assert response.status_code==200 and 'Проверьте название' in response.text
    assert selected_visibility(response.text)==['private']
    assert selected_people(response.text)==set()
    with edit_app.app_context():
        doc=db.session.get(Document,doc_id);assert not doc.private and {p.id for p in doc.people}=={1,2}
    response=owner.post(path,data=data(title='Corrected title',visibility='private',person_ids=[]))
    assert response.status_code==302
    with edit_app.app_context():
        doc=db.session.get(Document,doc_id);assert doc.private and not doc.people
    assert editor.get(path).status_code==404
    assert editor.get(f'/tree/documents/{doc_id}/file').status_code==404


def test_file_limit_and_foreign_draft(edit_app):
    owner=client(edit_app,1);editor=client(edit_app,2)
    edit_app.config['DOCUMENT_LIMIT']=25
    response=owner.post('/tree/documents/new',data=data(visibility='private',file=(io.BytesIO(b'x'*26),'bad.png')))
    assert response.status_code==413
    assert selected_people(response.text)=={'1','2'} and selected_visibility(response.text)==['private']
    assert 'Выберите файл заново' in response.text and 'Draft document' in response.text
    response=owner.post('/tree/documents/new',data=data(title='',person_ids=['1','3']))
    assert response.status_code==200 and selected_people(response.text)=={'1'}
    assert 'Foreign Secret' not in response.text
    response=editor.post('/tree/documents/new',data=data(title='',visibility='private'))
    assert response.status_code==200 and selected_visibility(response.text)==['tree']
    assert owner.post('/tree/documents/new',data=data(person_ids=['3'],file=png())).status_code==404
    assert editor.post('/tree/documents/new',data=data(visibility='private',file=png())).status_code==403
    with edit_app.app_context():
        assert Document.query.count()==0 and Activity.query.filter_by(tree_id=1,kind='files').count()==0
    assert not list(Path(edit_app.config['DOCUMENT_FOLDER']).glob('*'))
