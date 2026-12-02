function Header({ user, onAuthClick, onLogout, currentView, onViewChange, currentZip, onZipClick }) {
  const [showDropdown, setShowDropdown] = React.useState(false);
  const [showMobileMenu, setShowMobileMenu] = React.useState(false);
  const headerRef = React.useRef(null);
  const role = String(user?.role || '').toLowerCase();
  const isAdmin = user?.is_admin === true || role === 'admin';
  const { t } = (typeof window !== 'undefined' && window.useTranslation)
    ? window.useTranslation()
    : { t: (k, fb) => fb || k, language: 'en' };
  const zipLabel = currentZip || 'ZIP';

  React.useEffect(() => {
    const handleClickOutside = (event) => {
      if (showDropdown && !event.target.closest('.dropdown-container')) {
        setShowDropdown(false);
      }
    };
    document.addEventListener('click', handleClickOutside);
    return () => document.removeEventListener('click', handleClickOutside);
  }, [showDropdown]);

  // Publish the header's rendered height so full-height views (the map)
  // can size themselves to exactly the space left below it.
  React.useEffect(() => {
    const el = headerRef.current;
    if (!el) return undefined;
    const publish = () => {
      document.documentElement.style.setProperty('--fm-header-h', `${el.offsetHeight}px`);
    };
    publish();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', publish);
      return () => window.removeEventListener('resize', publish);
    }
    const ro = new ResizeObserver(publish);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  React.useEffect(() => {
    if (!showMobileMenu) return undefined;
    const onKey = (e) => { if (e.key === 'Escape') setShowMobileMenu(false); };
    document.addEventListener('keydown', onKey);
    // Lets floating widgets (the assistant bubble) step aside while open.
    document.body.classList.add('fm-mobile-menu-open');
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.classList.remove('fm-mobile-menu-open');
    };
  }, [showMobileMenu]);

  const handlePrimaryAction = () => {
    if (user) {
      if (role === 'donor') {
        onViewChange?.('create');
      } else if (isAdmin && role === 'admin') {
        window.openAdminPanel?.();
      } else {
        window.showFoodSearch?.();
      }
    } else {
      onAuthClick();
    }
    setShowDropdown(false);
    setShowMobileMenu(false);
  };

  const primaryLabel = user && role === 'donor'
    ? t('header.share_food', 'Share Food')
    : user && role === 'admin'
    ? t('header.admin_panel', 'Admin Panel')
    : t('header.find_food', 'Find Food');

  const closeMobileAnd = (fn) => () => {
    setShowMobileMenu(false);
    fn?.();
  };

  const mobileItemClass = 'flex items-center gap-3 w-full text-left px-4 py-3 text-[15px] text-gray-800 hover:bg-gray-50 active:bg-gray-100';

  return (
    <header ref={headerRef} className="fm-app-header relative z-40 bg-white border-b border-gray-200 px-3 sm:px-4 py-1.5 sm:py-2 shadow-sm">
      <div className="flex justify-between items-center gap-2 sm:gap-3">
        <div className="flex items-center gap-2 sm:gap-3 min-w-0">
          <a href="/" className="flex items-center gap-2 cursor-pointer shrink-0">
            <img
              src="/assets/logos/foodmaps-logo.png"
              alt="Do Good Food Maps"
              className="w-11 h-11 sm:w-16 sm:h-16 rounded-full object-cover"
            />
          </a>
          <button
            type="button"
            onClick={onZipClick}
            title="Update search area"
            className="flex items-center gap-1 sm:gap-1.5 px-2 sm:px-2.5 py-1.5 bg-green-50 hover:bg-green-100 border border-green-600 text-green-800 rounded-md text-sm transition-colors shrink-0"
          >
            <span className="text-[10px] font-semibold uppercase tracking-wide text-green-700">ZIP</span>
            <span className="font-semibold tabular-nums">{zipLabel}</span>
          </button>
        </div>

        {/* Mobile: one primary action plus a menu holding everything else. */}
        <div className="flex sm:hidden items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={handlePrimaryAction}
            className="px-3.5 py-2 bg-green-600 hover:bg-green-700 text-white rounded-lg font-medium text-sm transition-colors whitespace-nowrap"
          >
            {user ? primaryLabel : t('header.login', 'Sign in')}
          </button>
          <button
            type="button"
            onClick={() => setShowMobileMenu(v => !v)}
            aria-label={showMobileMenu ? 'Close menu' : 'Open menu'}
            aria-expanded={showMobileMenu}
            className="w-11 h-11 flex items-center justify-center rounded-lg bg-gray-100 hover:bg-gray-200 text-gray-700"
          >
            {showMobileMenu ? (
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12" /></svg>
            ) : (
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16" /></svg>
            )}
          </button>
        </div>

        <div className="hidden sm:flex items-center gap-2 flex-wrap justify-end">
          {user && (
            <button
              onClick={() => window.openMessageSupport?.()}
              className="px-4 py-2.5 bg-gray-100 hover:bg-gray-200 text-gray-700 rounded-lg font-medium text-sm transition-colors flex items-center gap-2"
              title="Message Support"
            >
              <span>💬</span>
              <span className="hidden sm:inline">{t('header.support', 'Support')}</span>
            </button>
          )}
          <button
            onClick={() => window.openFeedbackModal?.()}
            className="px-4 py-2.5 bg-gray-100 hover:bg-gray-200 text-gray-700 rounded-lg font-medium text-sm transition-colors flex items-center gap-2"
            title="Send Feedback or Report an Issue"
          >
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="lg:hidden"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" /></svg>
            <span className="hidden lg:inline">{t('header.feedback', 'Feedback')}</span>
          </button>
          {window.LanguagePicker ? (
            <LanguagePicker />
          ) : (
            <div data-language-picker></div>
          )}
          <button
            onClick={handlePrimaryAction}
            className="px-5 py-2.5 bg-green-600 hover:bg-green-700 text-white rounded-lg font-medium text-sm transition-colors"
          >
            {primaryLabel}
          </button>
          {user ? (
            <div className="relative dropdown-container">
              <button
                onClick={() => setShowDropdown(!showDropdown)}
                data-tutorial="profile-menu-toggle"
                className="flex items-center gap-2 px-4 py-2.5 bg-gray-100 hover:bg-gray-200 rounded-lg font-medium text-sm transition-colors"
              >
                {user.name}
                <span className="text-xs">{showDropdown ? '▲' : '▼'}</span>
              </button>

              {showDropdown && (
                <div className="absolute right-0 mt-2 w-48 bg-white rounded-lg shadow-xl border border-gray-200 py-1 z-50">
                  <button
                    onClick={() => {
                      onViewChange?.('dashboard');
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100"
                  >
                    {t('header.dashboard', 'Dashboard')}
                  </button>
                  <button
                    onClick={() => {
                      window.openUserProfile?.();
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100"
                  >
                    {t('header.profile_settings', 'Profile Settings')}
                  </button>
                  <button
                    onClick={() => {
                      window.openUserProfile?.('accessibility');
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100"
                  >
                    {t('header.accessibility', 'Accessibility')}
                  </button>
                  {role === 'donor' && (
                    <button
                      onClick={() => {
                        window.openDonorImpact?.();
                        setShowDropdown(false);
                      }}
                      className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-purple-50"
                    >
                       My Impact
                    </button>
                  )}
                  {role === 'recipient' && (
                    <button
                      onClick={() => {
                        window.openDistributionMap?.();
                        setShowDropdown(false);
                      }}
                      className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100"
                  >
                    Distribution Centers
                  </button>)}
                  <button
                    onClick={() => {
                      window.openTutorial?.();
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 border-t border-gray-200"
                  >
                    How It Works
                  </button>
                  {isAdmin && (
                    <button
                      onClick={() => {
                        window.openAdminPanel?.();
                        setShowDropdown(false);
                      }}
                      className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 text-green-800 font-medium"
                    >
                      {t('header.admin_panel', 'Admin Panel')}
                    </button>
                  )}
                  {role === 'recipient' && (
                    <div className="border-t-2 border-purple-200 mt-1">
                      <div className="px-4 py-2 text-[11px] font-bold uppercase tracking-wider text-purple-700 bg-gradient-to-r from-purple-50 via-blue-50 to-green-50 flex items-center gap-2">
                        <span aria-hidden="true">✨</span>
                        <span>{t('ai.assistant', 'Your AI Assistant')}</span>
                      </div>
                      <button
                        onClick={() => {
                          window.openMealSuggestions?.();
                          setShowDropdown(false);
                        }}
                        className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-gradient-to-r from-green-50 to-blue-50 font-semibold"
                      >
                        🍽️ {t('ai.meal_suggestions', 'AI Meal Suggestions')}
                      </button>
                      <button
                        onClick={() => {
                          window.openSpoilageAlerts?.();
                          setShowDropdown(false);
                        }}
                        className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-red-50"
                      >
                        ⚠️ {t('ai.spoilage_alerts', 'Spoilage Risk Alerts')}
                      </button>
                      <button
                        onClick={() => {
                          window.openStorageCoach?.();
                          setShowDropdown(false);
                        }}
                        className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-purple-50"
                      >
                        🧊 {t('ai.storage_coach', 'AI Storage Coach')}
                      </button>
                      <button
                        onClick={() => {
                          window.openSmartNotifications?.();
                          setShowDropdown(false);
                        }}
                        className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-blue-50"
                      >
                        🔔 {t('ai.smart_notifications', 'Smart Notifications')}
                      </button>
                    </div>
                  )}
                  <button
                    onClick={() => {
                      window.openSMSConsent?.();
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-indigo-50 font-semibold border-t-2 border-indigo-200"
                  >
                    SMS Text Notifications
                  </button>
                  {role === 'recipient' && (
                    <button
                      onClick={() => {
                        window.openPickupReminders?.();
                        setShowDropdown(false);
                      }}
                      className="block w-full text-left px-4 py-2 text-sm hover:bg-gray-100 bg-blue-50"
                    >
                      Pickup Reminders
                    </button>
                  )}
                  <button
                    onClick={() => {
                      onLogout?.();
                      setShowDropdown(false);
                    }}
                    className="block w-full text-left px-4 py-2 text-sm text-red-600 hover:bg-gray-100"
                  >
                    {t('header.logout', 'Logout')}
                  </button>
                </div>
              )}
            </div>
          ) : (
            <button
              onClick={onAuthClick}
              className="px-6 py-2.5 bg-green-600 hover:bg-green-700 text-white rounded-lg font-medium text-sm transition-colors"
            >
              {t('header.login', 'Sign in')}
            </button>
          )}
        </div>
      </div>

      {showMobileMenu && (
        <div className="sm:hidden">
          <div
            className="fixed inset-0 top-[var(--fm-header-h,56px)] bg-black/30 z-40"
            onClick={() => setShowMobileMenu(false)}
            aria-hidden="true"
          />
          <nav
            aria-label="Menu"
            className="absolute left-0 right-0 top-full z-50 bg-white border-b border-gray-200 shadow-lg max-h-[calc(100dvh-var(--fm-header-h,56px))] overflow-y-auto pb-[env(safe-area-inset-bottom)]"
          >
            <div className="px-4 py-3 flex items-center justify-between gap-3 border-b border-gray-100">
              <span className="text-[15px] text-gray-800">{t('header.language', 'Language')}</span>
              {window.LanguagePicker ? <LanguagePicker /> : <div data-language-picker></div>}
            </div>
            {user ? (
              <>
                <div className="px-4 pt-3 pb-2 text-xs uppercase tracking-wide text-gray-500 truncate">{user.name}</div>
                {role !== 'donor' && role !== 'admin' ? null : (
                  <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.showFoodSearch?.())}>
                    {t('header.find_food', 'Find Food')}
                  </button>
                )}
                <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => onViewChange?.('dashboard'))}>
                  {t('header.dashboard', 'Dashboard')}
                </button>
                <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openUserProfile?.())}>
                  {t('header.profile_settings', 'Profile Settings')}
                </button>
                <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openUserProfile?.('accessibility'))}>
                  {t('header.accessibility', 'Accessibility')}
                </button>
                {role === 'donor' && (
                  <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openDonorImpact?.())}>
                    My Impact
                  </button>
                )}
                {role === 'recipient' && (
                  <>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openDistributionMap?.())}>
                      Distribution Centers
                    </button>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openMealSuggestions?.())}>
                      🍽️ {t('ai.meal_suggestions', 'AI Meal Suggestions')}
                    </button>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openSpoilageAlerts?.())}>
                      ⚠️ {t('ai.spoilage_alerts', 'Spoilage Risk Alerts')}
                    </button>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openStorageCoach?.())}>
                      🧊 {t('ai.storage_coach', 'AI Storage Coach')}
                    </button>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openSmartNotifications?.())}>
                      🔔 {t('ai.smart_notifications', 'Smart Notifications')}
                    </button>
                    <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openPickupReminders?.())}>
                      Pickup Reminders
                    </button>
                  </>
                )}
                <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openSMSConsent?.())}>
                  SMS Text Notifications
                </button>
                {isAdmin && role !== 'admin' && (
                  <button type="button" className={`${mobileItemClass} text-green-800 font-medium`} onClick={closeMobileAnd(() => window.openAdminPanel?.())}>
                    {t('header.admin_panel', 'Admin Panel')}
                  </button>
                )}
                <div className="border-t border-gray-100 my-1" />
                <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openMessageSupport?.())}>
                  💬 {t('header.support', 'Support')}
                </button>
              </>
            ) : (
              <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.showFoodSearch?.())}>
                {t('header.find_food', 'Find Food')}
              </button>
            )}
            <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openTutorial?.())}>
              How It Works
            </button>
            <button type="button" className={mobileItemClass} onClick={closeMobileAnd(() => window.openFeedbackModal?.())}>
              {t('header.feedback', 'Feedback')}
            </button>
            {user && (
              <button
                type="button"
                className={`${mobileItemClass} text-red-600 border-t border-gray-100`}
                onClick={closeMobileAnd(() => onLogout?.())}
              >
                {t('header.logout', 'Logout')}
              </button>
            )}
          </nav>
        </div>
      )}
    </header>
  );
}

window.Header = Header;
