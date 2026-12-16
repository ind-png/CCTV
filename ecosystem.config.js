const path = require('path');

module.exports = {
  apps: [
    {
      name: 'camera-inspector',
      script: path.join(__dirname, 'backend', 'main.py'),
      cwd: __dirname,
      interpreter:
        process.env.CAMERA_INSPECTOR_PYTHON ||
        path.join(__dirname, '.venv', 'Scripts', 'python.exe'),
      exec_mode: 'fork',
      instances: 1,
      autorestart: true,
      watch: false,
      restart_delay: 3000,
      env: {
        PYTHONUNBUFFERED: '1',
        PYTHONUTF8: '1',
      },
    },
  ],
};
