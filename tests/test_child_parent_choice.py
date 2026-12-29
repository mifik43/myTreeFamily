"""A stale second-parent picker must never silently create an incomplete family link."""
from models import AuditLog, Marriage, Person, TreePermission, db, utc_now
from test_edit_guard import edit_app, client


def add_spouses(app):
    with app.app_context():
        db.session.get(Person, 1).gender = 'M'
        db.session.add_all([Person(id=4, tree_id=1, name='Spouse',surname='Fixture',gender='F'),
                            Person(id=5, tree_id=1, name='Unrelated',surname='Fixture',gender='F'),
                            Person(id=6, tree_id=1, name='Duplicate',surname='Child',gender='M',birth_year=2005)])
        db.session.flush()
        # Explicit ids in the synthetic shared fixture do not advance PG sequences.
        if db.engine.dialect.name == 'postgresql':
            db.session.execute(db.text("SELECT setval(pg_get_serial_sequence('person','id'), (SELECT MAX(id) FROM person), true)"))
        db.session.add(Marriage(husband_id=1,wife_id=4))
        db.session.commit()


def child_data(**changes):
    return dict(tree_context=1, surname='Child', name='Newborn', gender='F', birth_date_input='04.05.2005',
                birth_notes='Birth draft', birth_city='Draft city', extra_info='Draft note', second_parent_id=4, **changes)


def test_deleted_second_parent_preserves_draft(edit_app):
    add_spouses(edit_app)
    owner=client(edit_app,1)
    path='/person/1/add_child'
    assert 'Fixture Spouse' in owner.get(path).text
    with edit_app.app_context():
        db.session.get(Person,4).deleted_at=utc_now(); db.session.commit()
    result=owner.post(path,data=child_data())
    assert result.status_code==409
    assert 'Повторно выберите второго родителя' in result.text
    for draft in ('Newborn','04.05.2005','Birth draft','Draft city','Draft note'):
        assert draft in result.text
    assert 'Fixture Spouse' not in result.text
    with edit_app.app_context():
        assert Person.query.filter_by(name='Newborn').count()==0
        assert AuditLog.query.filter_by(action='create').count()==0
    data=child_data(); data['second_parent_id']='unknown'
    assert owner.post(path,data=data).status_code==302
    with edit_app.app_context():
        child=Person.query.filter_by(name='Newborn').one()
        assert child.father_id==1 and child.mother_id is None and child.birth_city=='Draft city'


def test_current_choice_and_foreign_invalid_rejected(edit_app):
    add_spouses(edit_app)
    owner=client(edit_app,1); path='/person/1/add_child'
    for invalid in (3,5,1,'bad', ['4','3']):
        data=child_data(); data['second_parent_id']=invalid
        response=owner.post(path,data=data)
        assert response.status_code==409
        assert 'Foreign Secret' not in response.text
    data=child_data(); data['tree_context']=2
    assert owner.post(path,data=data).status_code==409
    data=child_data(); data.pop('tree_context')
    assert owner.post(path,data=data).status_code==409
    with edit_app.app_context():
        assert Person.query.filter_by(name='Newborn').count()==0
    assert owner.post(path,data=child_data()).status_code==302
    with edit_app.app_context():
        child=Person.query.filter_by(name='Newborn').one()
        assert child.father_id==1 and child.mother_id==4


def test_duplicate_confirmation_rechecks_choice(edit_app):
    add_spouses(edit_app)
    owner=client(edit_app,1); path='/person/1/add_child'
    data=child_data(); data.update(name='Duplicate', gender='M')
    result=owner.post(path,data=data)
    assert result.status_code==200 and 'Найдены возможные дубликаты' in result.text
    confirmation=dict(tree_context=1, person_type='child', parent_id=1, second_parent_id=4,
                      surname='Child',name='Duplicate',gender='M',birth_year=2005,birth_month=5,birth_day=4,
                      birth_city='Draft city',extra_info='Draft note',existing_person_id=6)
    with edit_app.app_context():
        Marriage.query.filter_by(husband_id=1,wife_id=4).delete();db.session.commit()
    for action in ('confirm','use_existing'):
        result=owner.post('/confirm_person',data=dict(confirmation,action=action))
        assert result.status_code==409 and 'Повторно выберите второго родителя' in result.text
        assert 'Draft city' in result.text and 'Draft note' in result.text
    with edit_app.app_context():
        assert Person.query.filter_by(name='Duplicate').count()==1
        assert db.session.get(Person,6).father_id is None and db.session.get(Person,6).mother_id is None
        assert AuditLog.query.count()==0
        db.session.add(Marriage(husband_id=1,wife_id=4));db.session.commit()
    assert owner.post('/confirm_person',data=dict(confirmation,action='use_existing')).status_code==302
    with edit_app.app_context():
        assert db.session.get(Person,6).father_id==1 and db.session.get(Person,6).mother_id==4


def test_restricted_role_cannot_use_child_flow(edit_app):
    add_spouses(edit_app)
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).update({'role':'author'});db.session.commit()
    author=client(edit_app,2)
    assert author.post('/person/1/add_child',data=child_data()).status_code==403
    assert author.post('/confirm_person',data=dict(tree_context=1,person_type='child',parent_id=1,action='use_existing',existing_person_id=6)).status_code==403
