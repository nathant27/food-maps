// AuthModal component - handles user authentication
// Note: React is available globally from CDN, no import needed

function AuthModal({ onClose, onAuth }) {
  const [isLogin, setIsLogin] = React.useState(true);
  const [showDemoOptions, setShowDemoOptions] = React.useState(false);
  const [formData, setFormData] = React.useState({
    name: '',
    email: '',
    password: '',
    role: 'recipient',
    referralCode: '',
    approvalCode: ''
  });
  const [referralValid, setReferralValid] = React.useState(null);
  const [referrerName, setReferrerName] = React.useState('');
  const [approvalValid, setApprovalValid] = React.useState(null);
  const [approvalCommunityName, setApprovalCommunityName] = React.useState('');

  const demoUsers = [
    {
      id: 'demo_donor_1',
      name: 'Sarah Chen',
      email: 'sarah@foodbank.demo',
      role: 'donor',
      onboardingCompleted: true,
      address: '123 Restaurant Row, NYC',
      coords: { lat: 40.7128, lng: -74.0060 }
    },
    {
      id: 'demo_recipient_1',
      name: 'Maria Rodriguez',
      email: 'maria@family.demo',
      role: 'recipient',
      onboardingCompleted: true,
      address: '456 Community St, NYC',
      coords: { lat: 40.7200, lng: -73.9900 },
      household_size: 4
    },
    {
      id: 'demo_volunteer_1',
      name: 'Alex Kim',
      email: 'alex@volunteer.demo',
      role: 'volunteer',
      onboardingCompleted: true,
      address: '789 Helper Ave, NYC',
      coords: { lat: 40.7350, lng: -74.0050 },
      vehicle_info: { type: 'car', capacity: 'medium' }
    },
    {
      id: 'demo_dispatcher_1',
      name: 'Jordan Taylor',
      email: 'jordan@dispatch.demo',
      role: 'dispatcher',
      onboardingCompleted: true,
      address: 'NYC Food Distribution Center',
      coords: { lat: 40.7280, lng: -73.9950 }
    },
    {
      id: 'demo_admin_1',
      name: 'Admin User',
      email: 'admin@foodmaps.demo',
      role: 'admin',
      onboardingCompleted: true,
      address: 'Do Good Food Maps HQ',
      coords: { lat: 40.7500, lng: -73.9850 }
    },
    {
      id: 'demo_store_owner_1',
      name: 'Store Manager',
      email: 'manager@dogoods.demo',
      role: 'store_owner',
      storeId: 'dogoods-main',
      onboardingCompleted: true,
      address: 'DoGoods Distribution Center',
      coords: { lat: 40.7300, lng: -73.9800 }
    }
  ];

  const [authError, setAuthError] = React.useState('');
  const [captchaVerified, setCaptchaVerified] = React.useState(false);
  const [showPassword, setShowPassword] = React.useState(false);

  const parseJwt = (token) => {
    try {
      const parts = String(token || '').split('.');
      if (parts.length < 2) return null;
      let payload = parts[1];
      payload = payload.replace(/-/g, '+').replace(/_/g, '/');
      const pad = payload.length % 4;
      if (pad > 0) payload += '='.repeat(4 - pad);
      const json = atob(payload);
      try {
        return JSON.parse(json);
      } catch (e) {
        return JSON.parse(decodeURIComponent(escape(json)));
      }
    } catch (e) {
      return null;
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    console.log('Login form submitted');
    console.log('Captcha verified:', captchaVerified);
    console.log('Form data:', { email: formData.email, hasPassword: !!formData.password });

    // Check captcha verification
    if (!captchaVerified) {
      console.log('Captcha not verified');
      setAuthError('Please complete the captcha verification');
      return;
    }

    const normalizedEmail = String(formData.email || '').trim().toLowerCase();
    const userData = {
      name: formData.name,
      email: normalizedEmail,
      role: formData.role,
      isNewUser: !isLogin
    };
    if (/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(normalizedEmail) === false) {
      console.log('Invalid email format');
      setAuthError('Please enter a valid email address');
      return;
    }
    if (isLogin) {
      console.log('Attempting login for:', normalizedEmail);
      setAuthError('');
      try {
        const json = await (window.databaseService ? window.databaseService.authLogin(normalizedEmail, formData.password) : {});
        console.log('Login response:', json);
        if (json && json.success && json.token) {
          localStorage.setItem('auth_token', json.token);
          const payload = parseJwt(json.token);
          if (!payload) {
            setAuthError('Invalid token received');
            return;
          }
          console.log('Login - JWT payload:', payload);
          const loggedUser = {
            id: payload.sub || formData.email,
            name: payload.name || formData.email,
            email: payload.email || formData.email,
            role: payload.role || 'recipient',
            is_admin: Boolean(payload.is_admin),
            community_id: payload.community_id ?? null,
            address: payload.address || null,
          };
          console.log('Login - Setting current_user:', loggedUser);
          localStorage.setItem('current_user', JSON.stringify(loggedUser));
          onAuth(loggedUser);
          window.dispatchEvent(new CustomEvent('foodmaps:auth_changed'));
          onClose();
        } else {
          const err = (json && (json.error || json.message || json.detail)) || 'Sign in failed. Check your email and password.';
          setAuthError(err);
        }
      } catch (error) {
        console.error('auth request failed:', error);
        setAuthError(error.message || 'Network error');
        return;
      }
    } else {
      setAuthError('');
      if (!formData.approvalCode || !/^[A-Z]{3}\d{6}$/.test(formData.approvalCode)) {
        setAuthError('A valid approval code is required (3 letters + 6 digits).');
        return;
      }
      if (approvalValid === false) {
        setAuthError('Invalid or already used approval code.');
        return;
      }
      try {
        const registerData = {
          name: formData.name,
          email: normalizedEmail,
          password: formData.password,
          role: formData.role,
          referral_code: formData.referralCode || undefined,
          approval_code: formData.approvalCode
        };
        const json = await (window.databaseService ? window.databaseService.authRegister(registerData) : {});
        if (json && json.success) {
          // Auto-login after create
          const loginJson = await (window.databaseService ? window.databaseService.authLogin(normalizedEmail, formData.password) : {});
          if (loginJson && loginJson.success && loginJson.token) {
            localStorage.setItem('auth_token', loginJson.token);
            const payload = parseJwt(loginJson.token);
            const loggedUser = {
              id: payload && payload.sub ? payload.sub : formData.email,
              name: payload && payload.name ? payload.name : formData.name,
              email: payload?.email || formData.email,
              role: payload && payload.role ? payload.role : registerData.role,
              is_admin: Boolean(payload?.is_admin),
              community_id: payload?.community_id ?? null,
              address: payload?.address || null,
            };
            localStorage.setItem('current_user', JSON.stringify(loggedUser));
            onAuth(loggedUser);
            window.dispatchEvent(new CustomEvent('foodmaps:auth_changed'));
            onClose();
          } else {
            setAuthError('Account created, but sign-in failed. Please sign in with your new credentials.');
          }
        } else {
          const err = (json && (json.error || json.message)) || 'Account creation failed';
          const hint = String(err).toLowerCase().includes('already registered')
            ? ' Use Sign In, or click Forgot password to set a new one.'
            : '';
          setAuthError(`${err}${hint}`);
        }
      } catch (error) {
        console.error('request failed:', error);
        setAuthError('Network error');
        return;
      }
    }

  };

  const handleDemoLogin = (demoUser) => {
    onAuth(demoUser);
    onClose();
  };

  const handleInputChange = (field, value) => {
    setFormData({ ...formData, [field]: value });

    // Validate referral code in real-time when it changes
    if (field === 'referralCode') {
      const trimmedValue = value.trim().toUpperCase();
      if (trimmedValue.length >= 6) {
        // Debounce validation to avoid too many API calls
        if (window.referralValidationTimeout) {
          clearTimeout(window.referralValidationTimeout);
        }
        window.referralValidationTimeout = setTimeout(() => {
          validateReferralCode(trimmedValue);
        }, 500); // Wait 500ms after user stops typing
      } else {
        setReferralValid(null);
        setReferrerName('');
      }
    }

    if (field === 'approvalCode') {
      const trimmedValue = value.trim().toUpperCase();
      if (/^[A-Z]{3}\d{6}$/.test(trimmedValue)) {
        if (window.approvalValidationTimeout) {
          clearTimeout(window.approvalValidationTimeout);
        }
        window.approvalValidationTimeout = setTimeout(() => {
          validateApprovalCode(trimmedValue);
        }, 400);
      } else {
        setApprovalValid(trimmedValue.length >= 9 ? false : null);
        setApprovalCommunityName('');
      }
    }
  };

  const validateApprovalCode = async (code) => {
    if (!code || !/^[A-Z]{3}\d{6}$/.test(code)) {
      setApprovalValid(null);
      setApprovalCommunityName('');
      return;
    }
    try {
      const response = await fetch(`/api/approval-codes/validate?code=${encodeURIComponent(code)}`);
      if (!response.ok) {
        setApprovalValid(false);
        setApprovalCommunityName('');
        return;
      }
      const result = await response.json();
      setApprovalValid(result.valid === true);
      setApprovalCommunityName(result.valid === true ? (result.community_name || '') : '');
    } catch (error) {
      console.error('Error validating approval code:', error);
      setApprovalValid(false);
      setApprovalCommunityName('');
    }
  };

  const validateReferralCode = async (code) => {
    if (!code || code.length < 6) {
      setReferralValid(null);
      setReferrerName('');
      return;
    }

    try {
      const response = await fetch('/api/referral/validate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ code: code.trim().toUpperCase() })
      });

      if (!response.ok) {
        console.error('Referral validation failed:', response.status);
        setReferralValid(false);
        setReferrerName('');
        return;
      }

      const result = await response.json();
      setReferralValid(result.valid === true);
      setReferrerName(result.valid === true ? (result.referrer_name || '') : '');
    } catch (error) {
      console.error('Error validating referral code:', error);
      setReferralValid(false);
      setReferrerName('');
    }
  };

  try {
    return (
      <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center p-4 z-[10100]" data-name="auth-modal" data-file="js/components/auth/AuthModal.js">
        {/* The sign-up form is taller than many screens: cap the window at the
            visible height (dvh, with a vh fallback) and scroll the form inside it,
            so the title and close button stay in view. */}
        <div
          className="bg-white rounded-lg w-full max-w-md flex flex-col overflow-hidden max-h-[calc(100vh-2rem)]"
          style={{ maxHeight: 'calc(100dvh - 2rem)' }}
        >
          <div className="flex justify-between items-center px-6 pt-6 pb-4 border-b border-[var(--border-color)] shrink-0">
            <h2 className="text-xl font-bold text-[var(--text-primary)]">
              {isLogin ? 'Sign In' : 'Create Account'}
            </h2>
            <button onClick={onClose} className="text-[var(--text-secondary)] hover:text-[var(--text-primary)]" aria-label="Close">
              <div className="icon-x text-xl"></div>
            </button>
          </div>

          <div className="overflow-y-auto overscroll-contain px-6 pt-4 pb-6">
          <form onSubmit={handleSubmit} className="space-y-4">
            {!isLogin && (
              <div>
                <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">Name</label>
                <input
                  type="text"
                  required={!isLogin}
                  value={formData.name}
                  onChange={(e) => handleInputChange('name', e.target.value)}
                  className="w-full p-2 border border-[var(--border-color)] rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)]"
                />
              </div>
            )}

            <div>
              <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">Email</label>
              <input
                type="email"
                required
                value={formData.email}
                onChange={(e) => handleInputChange('email', e.target.value)}
                className="w-full p-2 border border-[var(--border-color)] rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)]"
              />
            </div>

            <div>
              <div className="flex justify-between items-center mb-1">
                <label className="block text-sm font-medium text-[var(--text-secondary)]">Password</label>
                {isLogin && (
                  <button
                    type="button"
                    onClick={() => {
                      onClose();
                      // Trigger forgot password modal
                      if (window.showForgotPasswordModal) {
                        window.showForgotPasswordModal();
                      }
                    }}
                    className="text-xs text-[var(--primary-color)] hover:underline"
                  >
                    Forgot password?
                  </button>
                )}
              </div>
              <div className="relative">
                <input
                  type={showPassword ? 'text' : 'password'}
                  required
                  value={formData.password}
                  onChange={(e) => handleInputChange('password', e.target.value)}
                  className="w-full p-2 pr-16 border border-[var(--border-color)] rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)]"
                  autoComplete={isLogin ? 'current-password' : 'new-password'}
                />
                <button
                  type="button"
                  onClick={() => setShowPassword((v) => !v)}
                  className="absolute inset-y-0 right-0 px-3 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  aria-label={showPassword ? 'Hide password' : 'Show password'}
                  aria-pressed={showPassword}
                >
                  {showPassword ? 'Hide' : 'Show'}
                </button>
              </div>
            </div>

            {!isLogin && (
              <div>
                <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">Role</label>
                <select
                  value={formData.role}
                  onChange={(e) => handleInputChange('role', e.target.value)}
                  className="w-full p-2 border border-[var(--border-color)] rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)]"
                >
                  <option value="recipient">Recipient</option>
                  <option value="donor">Donor</option>
                  {/* <option value="driver">Driver</option>
                  <option value="store_owner">Store Owner</option> */}
                </select>
              </div>
            )}

            {!isLogin && (
              <div>
                <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">
                  Approval Code <span className="text-red-500">*</span>
                </label>
                <input
                  type="text"
                  required
                  maxLength={9}
                  value={formData.approvalCode}
                  onChange={(e) => handleInputChange('approvalCode', e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ''))}
                  placeholder="e.g. RBE123456"
                  className={`w-full p-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)] ${approvalValid === true ? 'border-green-500' :
                    approvalValid === false ? 'border-red-500' :
                      'border-[var(--border-color)]'
                    }`}
                />
                {approvalValid === true && (
                  <div className="text-sm text-green-600 mt-1">
                    Valid{approvalCommunityName ? ` — joins ${approvalCommunityName}` : ''}
                  </div>
                )}
                {approvalValid === false && formData.approvalCode && (
                  <div className="text-sm text-red-600 mt-1">
                    Invalid or already used approval code
                  </div>
                )}
                <div className="text-xs text-[var(--text-secondary)] mt-1">
                  Required. Get this from your school or Do Good Food Maps coordinator.
                </div>
              </div>
            )}

            {!isLogin && (
              <div>
                <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">
                  Referral Code (Optional)
                </label>
                <input
                  type="text"
                  value={formData.referralCode}
                  onChange={(e) => handleInputChange('referralCode', e.target.value.toUpperCase())}
                  placeholder="Enter referral code"
                  className={`w-full p-2 border rounded-lg focus:outline-none focus:ring-2 focus:ring-[var(--primary-color)] ${referralValid === true ? 'border-green-500' :
                    referralValid === false ? 'border-red-500' :
                      'border-[var(--border-color)]'
                    }`}
                />
                {referralValid === true && referrerName && (
                  <div className="text-sm text-green-600 mt-1">
                     Referred by {referrerName}
                  </div>
                )}
                {referralValid === false && formData.referralCode && (
                  <div className="text-sm text-red-600 mt-1">
                    Invalid referral code
                  </div>
                )}
              </div>
            )}

            {typeof SimpleCaptcha !== 'undefined' ? (
              <SimpleCaptcha onVerify={setCaptchaVerified} />
            ) : (
              <div className="mb-4 p-3 bg-yellow-50 border border-yellow-200 rounded text-sm text-yellow-800">
                Captcha loading...
              </div>
            )}

            <button
              type="submit"
              className={`btn-primary w-full ${!captchaVerified || (!isLogin && approvalValid !== true) ? 'opacity-50 cursor-not-allowed' : ''
                }`}
              disabled={!captchaVerified || (!isLogin && approvalValid !== true)}
            >
              {isLogin ? 'Sign In' : 'Create Account'}
            </button>
            {authError && (
              <div className="text-sm text-red-600 mt-2" role="alert">{authError}</div>
            )}
          </form>



          <div className="mt-4 text-center">
            <button
              onClick={() => setIsLogin(!isLogin)}
              className="text-sm text-[var(--primary-color)] hover:underline"
            >
              {isLogin ? "Don't have an account? Sign up" : "Already have an account? Sign in"}
            </button>
          </div>
          </div>
        </div>
      </div>
    );
  } catch (error) {
    console.error('AuthModal component error:', error);
    return null;
  }
}
