"""Historical calendar labels and anniversaries must respect actual event dates."""
from datetime import date

from family_tools import family_events, marriages_for
from models import Marriage, Person, db
from occasions import upcoming
from test_edit_guard import edit_app, client


def fixture(app):
    with app.app_context():
        p=db.session.get(Person,1)
        p.birth_year,p.birth_month,p.birth_day=1980,2,29
        p.death_year,p.death_month,p.death_day=2025,3,1
        p=db.session.get(Person,2)
        p.gender='F';p.birth_year,p.birth_month,p.birth_day=1981,6,15
        p.death_year,p.death_month,p.death_day=2025,3,1
        db.session.add(Marriage(husband_id=1,wife_id=2,marriage_date=date(2000,2,29),divorce_date=date(2025,3,1)))
        db.session.get(Person,3).birth_year=1990;db.session.get(Person,3).birth_month=2;db.session.get(Person,3).birth_day=28
        db.session.commit()


def test_calendar_full_dates_in_same_year(edit_app):
    fixture(edit_app)
    editor=client(edit_app,2)
    page=editor.get('/tree/calendar?year=2025&month=2')
    assert page.status_code==200
    assert '28.02' in page.text and 'День рождения · 29.02.1980' in page.text
    assert 'Годовщина свадьбы · 29.02.2000' in page.text
    assert 'Foreign Secret' not in page.text
    later=editor.get('/tree/calendar?year=2025&month=6').text
    assert 'Дата рождения · 15.06.1981' in later and 'День рождения · 15.06.1981' not in later
    assert 'Годовщина свадьбы' not in editor.get('/tree/calendar?year=2026&month=2').text
    assert 'День памяти · 01.03.2025' in editor.get('/tree/calendar?year=2026&month=3').text
    with edit_app.app_context():
        people={p.id:p for p in Person.query.filter_by(tree_id=1)}
        assert not upcoming(people,date(2025,2,28),days=0)
        assert not upcoming(people,date(2026,2,28),days=0)
        assert len(upcoming(people,date(2026,3,1),days=0))==2


def test_partial_death_dates_and_divorce_on_anniversary(edit_app):
    fixture(edit_app)
    with edit_app.app_context():
        p=db.session.get(Person,1)
        p.death_day=None; p.death_month=3
        m=Marriage.query.one();m.divorce_date=date(2025,2,28)
        db.session.commit()
        people={p.id:p for p in Person.query.filter_by(tree_id=1)}
        rows=family_events(people,marriages_for(people),2025)
        assert any(label=='День рождения' and person.id==1 for _,label,person,_,_ in rows)
        assert not any(label=='Годовщина свадьбы' for _,label,_,_,_ in rows)
        p.death_month=2;db.session.commit()
        rows=family_events(people,marriages_for(people),2025)
        assert any(label=='Дата рождения' and person.id==1 for _,label,person,_,_ in rows)
        p.death_month=None;db.session.commit()
        rows=family_events(people,marriages_for(people),2025)
        assert any(label=='Дата рождения' and person.id==1 for _,label,person,_,_ in rows)


def test_reminders_keep_anniversary_before_actual_divorce_only(edit_app):
    fixture(edit_app)
    with edit_app.app_context():
        for p in Person.query.filter_by(tree_id=1):
            p.death_year=p.death_month=p.death_day=None
        db.session.commit()
        people={p.id:p for p in Person.query.filter_by(tree_id=1)}
        before=upcoming(people,date(2025,2,28),days=0)
        after=upcoming(people,date(2026,2,28),days=0)
        assert any(e[1]=='Годовщина свадьбы' for e in before)
        assert not any(e[1]=='Годовщина свадьбы' for e in after)
