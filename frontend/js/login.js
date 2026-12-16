const loginForm = document.getElementById('loginForm');
const loginButton = document.getElementById('loginButton');
const loginError = document.getElementById('loginError');
const passwordInput = document.getElementById('password');
const passwordToggle = document.getElementById('togglePassword');
const currentYear = document.getElementById('currentYear');

if (currentYear) currentYear.innerText = new Date().getFullYear();

if (passwordToggle && passwordInput) {
    passwordToggle.addEventListener('click', () => {
        const showPassword = passwordInput.type === 'password';
        passwordInput.type = showPassword ? 'text' : 'password';
        passwordToggle.setAttribute('aria-pressed', String(showPassword));
        passwordToggle.setAttribute(
            'aria-label',
            showPassword ? 'Hide password' : 'Show password'
        );
    });
}

async function redirectIfAuthenticated() {
    try {
        const response = await fetch('/api/auth/session', { cache: 'no-store' });
        if (!response.ok) {
            throw new Error('Could not check the current sign-in session.');
        }
        const session = await response.json();
        if (session.authenticated) window.location.replace('/');
    } catch (error) {
        loginError.innerText = error.message;
        loginError.hidden = false;
    }
}

loginForm.addEventListener('submit', async event => {
    event.preventDefault();
    loginError.hidden = true;
    loginButton.disabled = true;

    try {
        const response = await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                username: document.getElementById('username').value,
                password: passwordInput.value,
            }),
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || 'Sign-in failed.');
        }
        window.location.replace('/');
    } catch (error) {
        loginError.innerText = error.message;
        loginError.hidden = false;
        passwordInput.value = '';
        passwordInput.focus();
    } finally {
        loginButton.disabled = false;
    }
});

redirectIfAuthenticated();
