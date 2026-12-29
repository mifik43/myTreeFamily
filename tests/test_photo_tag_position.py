"""Tagging a person is independent of deleting or moving their position pin."""
from models import Activity, Notice, Photo, PhotoTag, TreePermission, db
from test_edit_guard import edit_app, client


def fixture(app):
    with app.app_context():
        db.session.add_all([Photo(id=1, person_id=1, filename='synthetic.png'),
                            Photo(id=2, person_id=3, filename='foreign.png')]);db.session.flush()
        db.session.add(PhotoTag(photo_id=1, person_id=2, x=25.5, y=75.25))
        db.session.add(Notice(user_id=1,tree_id=1,person_id=2,photo_id=1,kind='photo',subject='Synthetic tag',body=''))
        db.session.commit()


def tag_data(action='tag', **fields):
    return dict(tree_context=1,action=action,person_id=2,**fields)


def test_tag_without_position_keeps_existing_pin(edit_app):
    fixture(edit_app)
    editor=client(edit_app,2); path='/tree/gallery/1'
    assert editor.post(path,data=tag_data(x='',y='')).status_code==302
    with edit_app.app_context():
        pin=db.session.get(PhotoTag,(1,2))
        assert (pin.x,pin.y)==(25.5,75.25)
        assert Activity.query.filter_by(tree_id=1,kind='files').count()==0 and Notice.query.count()==1
    assert editor.post(path,data=tag_data(x=0,y=100)).status_code==302
    with edit_app.app_context():
        pin=db.session.get(PhotoTag,(1,2))
        assert (pin.x,pin.y)==(0,100)
    assert editor.post(path,data=tag_data('unpin')).status_code==302
    with edit_app.app_context():
        pin=db.session.get(PhotoTag,(1,2)); assert pin is not None and pin.x is None and pin.y is None
        assert Notice.query.count()==1 and Activity.query.filter_by(tree_id=1,kind='files').count()==2
    page=editor.get(path)
    assert 'Fixture Sibling' in page.text
    assert 'Убрать точку Fixture Sibling' not in page.text
    assert editor.post(path,data=tag_data('remove')).status_code==302
    with edit_app.app_context():
        assert db.session.get(PhotoTag,(1,2)) is None and Notice.query.count()==0


def test_pin_scope_validation_and_readonly(edit_app):
    fixture(edit_app)
    owner=client(edit_app,1); path='/tree/gallery/1'
    foreign=client(edit_app,2,tree=2)
    assert foreign.post(path,data=dict(tree_context=2,action='unpin',person_id=2)).status_code==404
    assert owner.post('/tree/gallery/2',data=tag_data('unpin')).status_code==404
    assert owner.post(path,data=dict(tree_context=1,action='unpin',person_id=3)).status_code==404
    assert owner.post(path,data=dict(tree_context=1,action='unpin',person_id=1)).status_code==404
    for x,y in [('NaN','50'),('50',''),('101','20'),('-1','20')]:
        assert owner.post(path,data=tag_data(x=x,y=y)).status_code==400
    assert owner.post(path,data=tag_data(x=['25','75'],y='50')).status_code==400
    assert owner.post(path,data=dict(tree_context=1,action='tag',person_id=1,x='',y='')).status_code==302
    with edit_app.app_context():
        tag=db.session.get(PhotoTag,(1,1)); assert tag is not None and tag.x is None and tag.y is None
        TreePermission.query.filter_by(user_id=2,tree_id=1).update({'role':'viewer'});db.session.commit()
    viewer=client(edit_app,2)
    assert viewer.post(path,data=tag_data('unpin')).status_code==403
    page=viewer.get(path)
    assert page.status_code==200 and 'Убрать точку Fixture Sibling' not in page.text
    with edit_app.app_context():
        pin=db.session.get(PhotoTag,(1,2));assert (pin.x,pin.y)==(25.5,75.25)
