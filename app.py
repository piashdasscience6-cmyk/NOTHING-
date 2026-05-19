import os
import json
import subprocess
import threading
import zipfile
import shutil
import time
import uuid
import io
import re
from pathlib import Path
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, request, jsonify, send_file, Response, session, render_template
from flask_cors import CORS
from werkzeug.utils import secure_filename
import jwt

# Configuration
BASE_DIR = Path(__file__).parent
SERVERS_DIR = BASE_DIR / "servers"
CONFIG_FILE = BASE_DIR / "config.json"
SERVERS_DIR.mkdir(exist_ok=True)

# Default configuration
DEFAULT_CONFIG = {
    "site_name": "NOTHING UNLIMITED HOSTING",
    "logo_url": "",
    "login_password": "admin",
    "admin_code": "60",
    "auto_login": False,
    "servers": {},
    "theme_color": "#0ea5e9"
}

# Global storage
processes = {}
logs = {}
logs_lock = threading.Lock()

app = Flask(__name__)
CORS(app)
app.secret_key = os.urandom(24).hex()

def load_config():
    """Load configuration from file"""
    if not CONFIG_FILE.exists():
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG.copy()
    try:        with open(CONFIG_FILE, 'r') as f:
            return json.load(f)
    except:
        return DEFAULT_CONFIG.copy()

def save_config(config):
    """Save configuration to file with locking"""
    temp_file = CONFIG_FILE.with_suffix('.tmp')
    try:
        with open(temp_file, 'w') as f:
            json.dump(config, f, indent=2)
        temp_file.rename(CONFIG_FILE)
    except Exception as e:
        print(f"Error saving config: {e}")
        if temp_file.exists():
            temp_file.unlink()

config = load_config()

def token_required(f):
    """JWT token decorator"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if config.get('auto_login', False):
            return f(*args, **kwargs)
        
        token = request.headers.get('Authorization')
        if not token:
            return jsonify({'error': 'Token missing'}), 401
        
        try:
            if token.startswith('Bearer '):
                token = token[7:]
            jwt.decode(token, app.secret_key, algorithms=['HS256'])
        except:
            return jsonify({'error': 'Token invalid'}), 401
        
        return f(*args, **kwargs)
    return decorated

def get_server_dir(server_id):
    """Get server directory path"""
    return SERVERS_DIR / server_id

def run_server_process(server_id, command, cwd):
    """Run server process in thread"""
    try:
        proc = subprocess.Popen(
            command.split(),
            cwd=cwd,            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            shell=False
        )
        processes[server_id] = proc
        logs[server_id] = [f"[{datetime.now().strftime('%H:%M:%S')}] Server started"]
        
        for line in proc.stdout:
            line = line.strip()
            if line:
                timestamp = datetime.now().strftime('%H:%M:%S')
                with logs_lock:
                    if server_id not in logs:
                        logs[server_id] = []
                    logs[server_id].append(f"[{timestamp}] {line}")
                    if len(logs[server_id]) > 1000:
                        logs[server_id] = logs[server_id][-1000:]
        
        proc.wait()
        with logs_lock:
            if server_id in logs:
                logs[server_id].append(f"[{datetime.now().strftime('%H:%M:%S')}] Server stopped")
    except Exception as e:
        with logs_lock:
            if server_id not in logs:
                logs[server_id] = []
            logs[server_id].append(f"[{datetime.now().strftime('%H:%M:%S')}] ERROR: {str(e)}")
    finally:
        if server_id in processes:
            del processes[server_id]

# Routes
@app.route('/')
def index():
    return render_template('index.html', config=config)

@app.route('/login')
def login_page():
    return render_template('login.html', config=config)

@app.route('/api/login', methods=['POST'])
def api_login():
    data = request.json
    password = data.get('password', '')
    
    if password == config.get('login_password', 'admin'):
        token = jwt.encode({
            'exp': datetime.utcnow() + timedelta(days=30)        }, app.secret_key, algorithm='HS256')
        return jsonify({'success': True, 'token': token})
    
    return jsonify({'success': False, 'error': 'Invalid password'}), 401

@app.route('/api/verify-code', methods=['POST'])
def verify_code():
    data = request.json
    code = data.get('code', '')
    
    if code == config.get('admin_code', '60'):
        return jsonify({'success': True})
    
    return jsonify({'success': False}), 401

@app.route('/api/servers', methods=['GET'])
@token_required
def get_servers():
    servers = []
    for server_id, server_data in config.get('servers', {}).items():
        status = 'running' if server_id in processes else 'stopped'
        servers.append({
            'id': server_id,
            **server_data,
            'status': status
        })
    return jsonify(servers)

@app.route('/api/create-server', methods=['POST'])
@token_required
def create_server():
    try:
        server_id = str(uuid.uuid4())[:8]
        server_name = request.form.get('name', 'unnamed')
        start_command = request.form.get('command', 'python main.py')
        server_label = request.form.get('label', server_name)
        password = request.form.get('password', '')
        
        server_dir = get_server_dir(server_id)
        server_dir.mkdir(exist_ok=True)
        
        # Handle file upload
        if 'file' in request.files:
            file = request.files['file']
            if file.filename:
                filepath = server_dir / secure_filename(file.filename)
                file.save(filepath)
                
                # Extract if ZIP
                if file.filename.endswith('.zip'):                    try:
                        with zipfile.ZipFile(filepath, 'r') as zip_ref:
                            zip_ref.extractall(server_dir)
                        filepath.unlink()  # Remove ZIP after extraction
                    except:
                        pass
        
        # Save server config
        config['servers'][server_id] = {
            'name': server_name,
            'label': server_label,
            'command': start_command,
            'password': password,
            'port': request.form.get('port', '8080'),
            'created_at': datetime.now().isoformat(),
            'auto_restart': False
        }
        save_config(config)
        
        return jsonify({
            'success': True,
            'server': {
                'id': server_id,
                'name': server_name,
                'label': server_label,
                'status': 'stopped'
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/server/<server_id>/upload-more', methods=['POST'])
@token_required
def upload_more_files(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    server_dir = get_server_dir(server_id)
    
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400
    
    filepath = server_dir / secure_filename(file.filename)
    
    # Handle conflict
    if filepath.exists():        action = request.form.get('conflict_action', 'skip')
        if action == 'replace':
            filepath.unlink()
        elif action == 'skip':
            return jsonify({'success': True, 'skipped': True})
        elif action == 'rename':
            base = filepath.stem
            ext = filepath.suffix
            counter = 1
            while filepath.exists():
                filepath = server_dir / f"{base}_{counter}{ext}"
                counter += 1
    
    file.save(filepath)
    
    # Extract if ZIP
    if file.filename.endswith('.zip'):
        try:
            with zipfile.ZipFile(filepath, 'r') as zip_ref:
                zip_ref.extractall(server_dir)
            filepath.unlink()
        except Exception as e:
            return jsonify({'error': f'Extraction failed: {str(e)}'}), 500
    
    return jsonify({'success': True})

@app.route('/api/server/<server_id>/start', methods=['POST'])
@token_required
def start_server(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    if server_id in processes:
        return jsonify({'error': 'Server already running'}), 400
    
    server_data = config['servers'][server_id]
    server_dir = get_server_dir(server_id)
    
    thread = threading.Thread(
        target=run_server_process,
        args=(server_id, server_data['command'], str(server_dir))
    )
    thread.daemon = True
    thread.start()
    
    time.sleep(0.5)  # Give it time to start
    
    return jsonify({'success': True, 'status': 'running'})

@app.route('/api/server/<server_id>/stop', methods=['POST'])@token_required
def stop_server(server_id):
    if server_id not in processes:
        return jsonify({'error': 'Server not running'}), 400
    
    proc = processes[server_id]
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except:
        proc.kill()
    
    del processes[server_id]
    
    return jsonify({'success': True, 'status': 'stopped'})

@app.route('/api/server/<server_id>/restart', methods=['POST'])
@token_required
def restart_server(server_id):
    if server_id in processes:
        stop_server(server_id)
        time.sleep(1)
    
    return start_server(server_id)

@app.route('/api/server/<server_id>/logs', methods=['GET'])
@token_required
def get_logs(server_id):
    def generate():
        last_index = 0
        while True:
            with logs_lock:
                current_logs = logs.get(server_id, [])
            
            if len(current_logs) > last_index:
                new_logs = current_logs[last_index:]
                for line in new_logs:
                    yield f"data: {line}\n\n"
                last_index = len(current_logs)
            
            time.sleep(0.5)
    
    return Response(generate(), mimetype='text/event-stream')

@app.route('/api/server/<server_id>/command', methods=['POST'])
@token_required
def run_command(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
        data = request.json
    command = data.get('command', '')
    server_dir = get_server_dir(server_id)
    
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=server_dir,
            capture_output=True,
            text=True,
            timeout=30
        )
        output = result.stdout + result.stderr
        return jsonify({'success': True, 'output': output})
    except subprocess.TimeoutExpired:
        return jsonify({'error': 'Command timed out'}), 408
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/server/<server_id>/files', methods=['GET'])
@token_required
def list_files(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    server_dir = get_server_dir(server_id)
    files = []
    
    for file_path in server_dir.rglob('*'):
        if file_path.is_file():
            rel_path = file_path.relative_to(server_dir)
            files.append({
                'name': str(rel_path),
                'size': file_path.stat().st_size,
                'path': str(file_path)
            })
    
    return jsonify(files)

@app.route('/api/server/<server_id>/files/edit', methods=['POST'])
@token_required
def edit_file(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    data = request.json
    filename = data.get('filename', '')
    content = data.get('content', '')
        server_dir = get_server_dir(server_id)
    filepath = server_dir / filename
    
    # Security check
    try:
        filepath.resolve().relative_to(server_dir.resolve())
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 403
    
    filepath.write_text(content)
    return jsonify({'success': True})

@app.route('/api/server/<server_id>/files/rename', methods=['POST'])
@token_required
def rename_file(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    data = request.json
    old_name = data.get('old_name', '')
    new_name = data.get('new_name', '')
    
    server_dir = get_server_dir(server_id)
    old_path = server_dir / old_name
    new_path = server_dir / new_name
    
    # Security check
    try:
        old_path.resolve().relative_to(server_dir.resolve())
        new_path.resolve().relative_to(server_dir.resolve())
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 403
    
    if not old_path.exists():
        return jsonify({'error': 'File not found'}), 404
    
    if new_path.exists():
        return jsonify({'error': 'Destination already exists'}), 409
    
    os.rename(old_path, new_path)
    return jsonify({'success': True})

@app.route('/api/server/<server_id>/files/delete', methods=['POST'])
@token_required
def delete_file(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    data = request.json
    filename = data.get('filename', '')    
    server_dir = get_server_dir(server_id)
    filepath = server_dir / filename
    
    # Security check
    try:
        filepath.resolve().relative_to(server_dir.resolve())
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 403
    
    if not filepath.exists():
        return jsonify({'error': 'File not found'}), 404
    
    os.remove(filepath)
    return jsonify({'success': True})

@app.route('/api/server/<server_id>/files/download', methods=['GET'])
@token_required
def download_file(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    filename = request.args.get('file', '')
    server_dir = get_server_dir(server_id)
    filepath = server_dir / filename
    
    # Security check
    try:
        filepath.resolve().relative_to(server_dir.resolve())
    except ValueError:
        return jsonify({'error': 'Invalid path'}), 403
    
    if not filepath.exists():
        return jsonify({'error': 'File not found'}), 404
    
    return send_file(
        filepath,
        as_attachment=True,
        download_name=filepath.name
    )

@app.route('/api/server/<server_id>/files/archive', methods=['GET'])
@token_required
def download_archive(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    server_dir = get_server_dir(server_id)
    server_name = config['servers'][server_id].get('label', server_id)
        buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        for file_path in server_dir.rglob('*'):
            if file_path.is_file():
                arcname = file_path.relative_to(server_dir)
                zf.write(file_path, arcname)
    
    buffer.seek(0)
    return send_file(
        buffer,
        as_attachment=True,
        download_name=f'{server_name}.zip',
        mimetype='application/zip'
    )

@app.route('/api/server/<server_id>/config', methods=['POST'])
@token_required
def update_config(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    data = request.json
    server_data = config['servers'][server_id]
    
    if 'command' in data:
        server_data['command'] = data['command']
    if 'auto_restart' in data:
        server_data['auto_restart'] = data['auto_restart']
    if 'password' in data:
        server_data['password'] = data['password']
    
    save_config(config)
    return jsonify({'success': True})

@app.route('/api/server/<server_id>/delete', methods=['POST'])
@token_required
def delete_server(server_id):
    if server_id not in config.get('servers', {}):
        return jsonify({'error': 'Server not found'}), 404
    
    # Stop if running
    if server_id in processes:
        processes[server_id].terminate()
        try:
            processes[server_id].wait(timeout=5)
        except:
            processes[server_id].kill()
        del processes[server_id]
    
    # Delete files    server_dir = get_server_dir(server_id)
    if server_dir.exists():
        shutil.rmtree(server_dir)
    
    # Remove from config
    del config['servers'][server_id]
    save_config(config)
    
    return jsonify({'success': True})

@app.route('/api/admin/settings', methods=['GET', 'POST'])
@token_required
def admin_settings():
    if request.method == 'GET':
        return jsonify({
            'site_name': config.get('site_name', 'NOTHING UNLIMITED HOSTING'),
            'logo_url': config.get('logo_url', ''),
            'login_password': config.get('login_password', 'admin'),
            'admin_code': config.get('admin_code', '60'),
            'auto_login': config.get('auto_login', False),
            'servers': config.get('servers', {})
        })
    
    data = request.json
    config['site_name'] = data.get('site_name', config['site_name'])
    config['logo_url'] = data.get('logo_url', config['logo_url'])
    config['admin_code'] = data.get('admin_code', config['admin_code'])
    config['auto_login'] = data.get('auto_login', config['auto_login'])
    
    if 'login_password' in data and data['login_password']:
        config['login_password'] = data['login_password']
    
    save_config(config)
    return jsonify({'success': True})

@app.route('/api/admin/change-password', methods=['POST'])
@token_required
def change_password():
    data = request.json
    new_password = data.get('password', '')
    
    if not new_password:
        return jsonify({'error': 'Password cannot be empty'}), 400
    
    config['login_password'] = new_password
    save_config(config)
    
    return jsonify({'success': True})

if __name__ == '__main__':    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False)