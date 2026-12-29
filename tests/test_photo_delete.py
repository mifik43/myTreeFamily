"""Photo deletion must preserve persisted files on DB errors and maintain tree scope."""
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from sqlalchemy.exc import SQLAlchemyError

from models import Person, Photo, TreePermission, db
from test_edit_guard import edit_app, client


def photo_fixture(app, shared=False):
    folder = Path(app.config['UPLOAD_FOLDER'])
    folder.mkdir(exist_ok=True)
    for name in ('portrait.png', 'next.png'):
        Image.new('RGB', (12, 12), 'blue').save(folder / name)
    with app.app_context():
        db.session.get(Person, 1).photo = 'portrait.png'
        db.session.add_all([Photo(id=1, person_id=1, filename='portrait.png'),
                            Photo(id=2, person_id=1, filename='next.png')])
        if shared:
            db.session.get(Person, 3).photo = 'portrait.png'
            db.session.add(Photo(id=3, person_id=3, filename='portrait.png'))
        db.session.commit()
    return folder


def test_delete_commit_failure_retains_original(edit_app):
    folder = photo_fixture(edit_app)
    owner = client(edit_app, 1)
    assert owner.get('/person/1/photo/1').status_code == 200  # initialize account activity before injecting commit error
    with patch('person_routes.db.session.commit', side_effect=SQLAlchemyError('synthetic rollback')):
        try:
            response = owner.post('/person/1/photo/1/delete', data={'tree_context': 1}, headers={'Accept': 'application/json'})
        except SQLAlchemyError:
            response = None
    assert (folder / 'portrait.png').exists()
    assert response is not None and response.status_code == 503
    with edit_app.app_context():
        assert db.session.get(Photo, 1) is not None
        assert db.session.get(Person, 1).photo == 'portrait.png'
    assert owner.get('/person/1/photo/1').status_code == 200


def test_delete_checked_scope_and_shared_file(edit_app):
    folder = photo_fixture(edit_app, shared=True)
    owner = client(edit_app, 1)
    foreign = client(edit_app, 2, tree=2)
    path = '/person/1/photo/1/delete'
    assert owner.post(path).status_code == 409
    assert owner.post(path, data={'tree_context': 2}).status_code == 409
    assert foreign.post(path, data={'tree_context': 2}).status_code == 404
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2, tree_id=1).update({'role':'viewer'})
        db.session.commit()
    assert client(edit_app, 2).post(path, data={'tree_context': 1}).status_code == 403
    response = owner.post(path, data={'tree_context': 1}, headers={'Accept':'application/json'})
    assert response.status_code == 204 and not response.data
    assert (folder / 'portrait.png').exists()  # another tree still references the bytes
    assert owner.get('/person/1/photo/1').status_code == 404
    assert foreign.get('/person/3/photo/3').status_code == 200
    with edit_app.app_context():
        assert db.session.get(Person, 1).photo == 'next.png'
        assert db.session.get(Photo, 1) is None
    response = owner.post('/person/1/photo/2/delete', data={'tree_context': 1})
    assert response.status_code == 302 and response.location.endswith('#materials')
    assert not (folder / 'next.png').exists()
    with edit_app.app_context():
        assert db.session.get(Person, 1).photo is None


def test_delete_ambiguous_commit_retains_file(edit_app):
    folder = photo_fixture(edit_app)
    owner = client(edit_app, 1)
    assert owner.get('/person/1/photo/1').status_code == 200
    original_commit = db.session.commit
    def committed_error():
        original_commit()
        raise SQLAlchemyError('synthetic disconnect after commit')
    with patch('person_routes.db.session.commit', side_effect=committed_error):
        response = owner.post('/person/1/photo/1/delete', data={'tree_context': 1}, headers={'Accept': 'application/json'})
    assert response.status_code == 503
    assert (folder / 'portrait.png').exists()
    with edit_app.app_context():
        assert db.session.get(Photo, 1) is None
        assert db.session.get(Person, 1).photo == 'next.png'
