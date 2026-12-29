"""Opening a cross-tree search hit must recheck the actual material before changing context."""
from models import Album, Article, Comment, Document, Memory, NewsPost, Person, Photo, Relocation, Story, TreePermission, db, utc_now
from test_edit_guard import edit_app, client


def fixture(app):
    with app.app_context():
        person=db.session.get(Person,2)
        db.session.add_all([
            Document(id=1,tree_id=1,uploader_id=1,filename='synthetic.pdf',title='Synthetic shared document',category='archive',private=False,people=[person]),
            Document(id=2,tree_id=2,uploader_id=2,filename='foreign.pdf',title='Synthetic foreign document',category='archive',private=False),
            Article(id=1,tree_id=1,editor_id=1,category='places',title='Synthetic article',body='Fixture'),
            Story(id=1,tree_id=1,year=1980,title='Synthetic story',body='Fixture',people=[person]),
            Photo(id=1,person_id=2,filename='synthetic.png'),
            Album(id=1,tree_id=1,title='Synthetic album'),
            Memory(id=1,person_id=2,title='Synthetic memory',filename='synthetic.ogg'),
            Relocation(id=1,person_id=2,origin='Synthetic origin',destination='Synthetic destination',year=1980),
            NewsPost(id=1,tree_id=1,author_id=1,title='Synthetic news',body='Fixture'),
            Comment(id=1,person_id=2,user_id=1,body='Synthetic comment'),
        ]);db.session.commit()


def open_data(kind,key=1,**fields):
    return {**dict(tree_context=2,target_tree=1,kind=kind,key=key,q='Synthetic',section=kind,scope='all'),**fields}


def active(browser):
    with browser.session_transaction() as state:
        return state.get('active_tree_id')


def test_private_stale_hit_keeps_current_tree_and_query(edit_app):
    fixture(edit_app)
    editor=client(edit_app,2,tree=2)
    result=editor.get('/search?q=Synthetic+shared&section=documents&scope=all')
    assert result.status_code==200 and 'Synthetic shared document' in result.text
    with edit_app.app_context():
        db.session.get(Document,1).private=True;db.session.commit()
    stale=editor.post('/search/open',data=open_data('documents',q='Synthetic shared'))
    assert stale.status_code==409
    assert active(editor)==2
    assert 'Результат недоступен' in stale.text and 'Synthetic shared document' not in stale.text
    assert '/search?q=Synthetic+shared' in stale.text and 'scope=all' in stale.text
    assert 'Synthetic shared document' not in editor.get('/search?q=Synthetic+shared&section=documents&scope=all').text
    assert editor.post('/search/open',data=open_data('documents',key=2)).status_code==409
    assert active(editor)==2


def test_valid_all_sections_and_derived_parent(edit_app):
    fixture(edit_app)
    for kind,key,expected,parent in (
        ('people',2,'/person/2',None),('articles',1,'/tree/encyclopedia/1',None),
        ('documents',1,'/tree/documents#document-1',None),('stories',1,'/tree/timeline#story-1',None),
        ('photos',1,'/tree/gallery/1',None),('albums',1,'/tree/gallery?album=1',None),
        ('audio',1,'/tree/audio#audio-1',None),('moves',1,'/tree/map?person=2#move-1',2),
        ('news',1,'/tree/news?post=1#post-1',None),('comments',1,'/person/2#comment-1',2),
    ):
        editor=client(edit_app,2,tree=2)
        form=open_data(kind,key,**({'parent':parent} if parent else {}))
        response=editor.post('/search/open',data=form)
        assert response.status_code==302 and response.location==expected,(kind,response.location)
        assert active(editor)==1
        if parent:
            editor=client(edit_app,2,tree=2)
            assert editor.post('/search/open',data=dict(form,parent=3)).status_code==409
            assert active(editor)==2


def test_hidden_records_and_revoked_permission_keep_context(edit_app):
    fixture(edit_app)
    editor=client(edit_app,2,tree=2)
    with edit_app.app_context():
        db.session.get(Person,2).deleted_at=utc_now();db.session.commit()
    for kind,key in [('people',2),('stories',1),('photos',1),('audio',1),('moves',1),('comments',1)]:
        stale=editor.post('/search/open',data=open_data(kind,key,parent=2))
        assert stale.status_code==409,kind
        assert active(editor)==2
        assert 'Fixture Sibling' not in stale.text
    with edit_app.app_context():
        TreePermission.query.filter_by(user_id=2,tree_id=1).delete();db.session.commit()
    assert editor.post('/search/open',data=open_data('documents')).status_code==403
    assert active(editor)==2
