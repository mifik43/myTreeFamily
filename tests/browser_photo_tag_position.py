"""Photo tagging on mobile keeps a saved pin until explicitly changed or unpinned."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright, expect
from PIL import Image
from werkzeug.serving import make_server
from werkzeug.security import generate_password_hash

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ.update(SECRET_KEY='synthetic-edit-browser-secret',DATABASE_URL='sqlite://',MAIL_SUPPRESS_SEND='true')

from app import create_app
from models import Account, Activity, Person, Photo, PhotoTag, Tree, TreePermission, User, db


def main():
    with tempfile.TemporaryDirectory(prefix='synthetic-edit-browser-') as tmp:
        temp=Path(tmp);cert,key=temp/'cert.pem',temp/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','1','-subj','/CN=localhost',
                        '-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        app=create_app(dict(TESTING=True,SQLALCHEMY_DATABASE_URI='sqlite:///'+str(temp/'test.db'),SECRET_KEY='edit-browser-only',
            WTF_CSRF_ENABLED=True,WTF_CSRF_SSL_STRICT=True,SESSION_COOKIE_SECURE=True,MAIL_SUPPRESS_SEND=True,MAIL_ADMIN_IDS=set(),
            SITE_ADMIN_IDS=set(),UPLOAD_FOLDER=str(temp/'uploads'),AUDIO_FOLDER=str(temp/'audio'),DOCUMENT_FOLDER=str(temp/'documents'),
            MAIL_DEFAULT_SENDER='site@example.test',YANDEX_MAPS_API_KEY=None))
        password='browser-synthetic-pass'
        with app.app_context():
            owner=User(username='edit-owner',password_hash=generate_password_hash(password),is_confirmed=True,email='owner@example.invalid')
            editor=User(username='edit-editor',password_hash=generate_password_hash(password),is_confirmed=True,email='editor@example.invalid')
            for user in (owner,editor):user.account=Account(verified_email=user.email)
            db.session.add_all([owner,editor]);db.session.flush()
            tree=Tree(name='Synthetic shared family',user_id=owner.id);db.session.add(tree);db.session.flush()
            db.session.add_all([TreePermission(user_id=owner.id,tree_id=tree.id,role='owner'),TreePermission(user_id=editor.id,tree_id=tree.id,role='editor')])
            person=Person(tree_id=tree.id,surname='Fixture',name='Owner',gender='M',birth_year=1980)
            tagged=Person(tree_id=tree.id,surname='Fixture',name='Sibling',gender='F',birth_year=1982)
            db.session.add_all([person,tagged]);db.session.flush();pid,tag_id=person.id,tagged.id
            person.photo='portrait.png'; photo=Photo(person_id=pid,filename=person.photo);db.session.add(photo);db.session.flush();photo_id=photo.id
            db.session.add(PhotoTag(photo_id=photo_id,person_id=tag_id,x=25.5,y=75.25)); tree_id,editor_id=tree.id,editor.id;db.session.commit()
            uploads=temp/'uploads';uploads.mkdir(exist_ok=True)
            Image.new('RGB',(900,1800),'blue').save(uploads/'portrait.png')
        server=make_server('127.0.0.1',0,app,threaded=True,ssl_context=(str(cert),str(key)))
        base=f'https://127.0.0.1:{server.server_port}';app.config['PUBLIC_BASE_URL']=base
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        path=f'/tree/gallery/{photo_id}'
        try:
            with sync_playwright() as pw:
                args={'headless':True,'args':['--no-sandbox']}
                if os.getenv('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                    args['executable_path']=os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
                browser=pw.chromium.launch(**args)
                def login(username,width):
                    ctx=browser.new_context(ignore_https_errors=True,service_workers='block',viewport={'width':width,'height':844})
                    ctx.route('**/*',lambda route:route.continue_() if route.request.url.startswith(base+'/') else route.abort())
                    page=ctx.new_page();page.goto(base+'/login');page.locator('[name=username]').fill(username);page.locator('[name=password]').fill(password)
                    page.locator('#login-form button').click();expect(page).not_to_have_url(re.compile(re.escape(base)+r'/login(?:\?.*)?$'));page.goto(base+path)
                    return ctx,page
                ctx,page=login('edit-editor',390)
                picture=page.locator('#picture')
                pin=page.locator('.photo-stage a.photo-pin')
                picker=page.get_by_role('combobox',name='Кого отметить')
                mark=page.get_by_role('button',name='Отметить',exact=True)
                def check_pin(x,y):
                    page.wait_for_function("document.getElementById('picture').complete && document.getElementById('picture').naturalWidth > 0")
                    expect(pin).to_have_count(1)
                    rectangle=picture.bounding_box(); point=pin.bounding_box()
                    assert rectangle and point
                    difference=(abs(point['x']+point['width']/2-(rectangle['x']+rectangle['width']*x/100)),
                                abs(point['y']+point['height']/2-(rectangle['y']+rectangle['height']*y/100)))
                    assert max(difference)<1.5, (difference,rectangle,point)
                check_pin(25.5,75.25)
                assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
                picker.select_option(str(tag_id)); mark.click(); expect(page).to_have_url(base+path)
                check_pin(25.5,75.25)
                with app.app_context():
                    assert Activity.query.filter_by(tree_id=tree_id,kind='files').count()==0
                # Discarding a newly selected point cannot remove the prior position.
                rectangle=picture.bounding_box(); picture.click(position={'x':rectangle['width']*.65,'y':rectangle['height']*.35})
                expect(page.locator('#pin')).to_be_visible()
                page.get_by_role('button',name='Сбросить выбранную точку').click()
                expect(page.locator('#pin')).to_be_hidden()
                picker.select_option(str(tag_id)); mark.click(); check_pin(25.5,75.25)
                rectangle=picture.bounding_box(); picture.click(position={'x':rectangle['width']*.65,'y':rectangle['height']*.35})
                picker.select_option(str(tag_id)); mark.click()
                with app.app_context():
                    saved=db.session.get(PhotoTag,(photo_id,tag_id)); x,y=saved.x,saved.y
                    assert abs(x-65)<1 and abs(y-35)<1,(x,y)
                check_pin(x,y)
                page.get_by_role('button',name='Убрать точку Fixture Sibling').click()
                expect(pin).to_have_count(0)
                expect(page.get_by_role('link',name='Fixture Sibling',exact=True)).to_be_visible()
                with app.app_context():
                    saved=db.session.get(PhotoTag,(photo_id,tag_id)); assert saved and saved.x is None and saved.y is None
                    assert Activity.query.filter_by(tree_id=tree_id,kind='files').count()==2
                page.goto(base+f'/tree/gallery?person={tag_id}')
                expect(page.locator(f'a[href="{path}"]')).to_be_visible()
                page.goto(base+path)
                with app.app_context():
                    TreePermission.query.filter_by(user_id=editor_id,tree_id=tree_id).update({'role':'viewer'});db.session.commit()
                page.reload()
                expect(page.get_by_role('link',name='Fixture Sibling',exact=True)).to_be_visible()
                expect(page.get_by_role('button',name='Отметить',exact=True)).to_have_count(0)
                expect(page.get_by_role('button',name='Снять отметку Fixture Sibling')).to_have_count(0)
                ctx.close();browser.close()
        finally:
            server.shutdown();thread.join(timeout=5)
    print('PASS: mobile HTTPS portrait photo, saved pin location, repeated marking and reset preserve location, explicit move/unpin, gallery filter and revoked edit permission.')


if __name__=='__main__':
    main()
