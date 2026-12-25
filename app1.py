"""Compatibility entrypoint for old launch scripts; use the current app factory."""
from app import create_app

app = create_app()

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5500, threaded=True)
