"""Локальное распознавание одной страницы, без отправки семейных документов в сеть."""
import os
from pathlib import Path
import subprocess

from flask import current_app
from PIL import Image, ImageOps
from io import BytesIO

from helpers import document_folder


def recognize(filename, page):
    path = document_folder() / filename
    if path.name != filename or not path.is_file() or path.is_symlink():
        raise ValueError('Оригинал документа недоступен.')
    if not 1 <= page <= 9999:
        raise ValueError('Укажите номер страницы от 1 до 9999.')
    try:
        if path.suffix == '.pdf':
            data = subprocess.run(
                ['pdftoppm', '-f', str(page), '-l', str(page), '-singlefile',
                 '-scale-to', '2400', '-png', str(path)],
                capture_output=True, check=True, timeout=15).stdout
            if not data:
                raise ValueError('Страница не найдена.')
        else:
            with Image.open(path, formats=('JPEG', 'PNG')) as image:
                image.thumbnail((3000, 3000))
                buf = BytesIO()
                ImageOps.exif_transpose(image).save(buf, format='PNG')
                data = buf.getvalue()
        models = Path(current_app.instance_path) / 'tessdata'
        command = ['tesseract', 'stdin', 'stdout', '-l', 'rus+eng']
        if (models / 'rus.traineddata').is_file():
            command.extend(['--tessdata-dir', str(models)])
        result = subprocess.run(command, input=data, capture_output=True, check=True, timeout=30,
                                env=dict(os.environ, OMP_THREAD_LIMIT='1'))
        text = result.stdout.decode('utf-8').strip()
        if not text:
            raise ValueError('Печатный текст не найден. Можно ввести его вручную.')
        return text
    except FileNotFoundError as exc:
        raise ValueError('Для распознавания нужны Tesseract и pdftoppm для PDF.') from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError('Распознавание заняло слишком много времени. Попробуйте меньший снимок.') from exc
    except (OSError, subprocess.CalledProcessError, Image.DecompressionBombError) as exc:
        raise ValueError('Не удалось прочитать страницу. Проверьте номер, файл и языки Tesseract.') from exc
