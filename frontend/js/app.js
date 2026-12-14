function getListingDeadlineTimestamp(listing) {
  const toTimestamp = (field) => {
    const value = listing?.[field];
    if (!value) return null;
    const parsed = typeof window.parseListingTime === 'function'
      ? window.parseListingTime(value, field)
      : new Date(value);
    const ts = parsed ? parsed.getTime() : NaN;
    return Number.isFinite(ts) ? ts : null;
  };

  const candidates = [
    toTimestamp('pickup_window_end'),
    toTimestamp('expiration_date')
  ].filter((value) => value != null);

  if (!candidates.length) return null;
  return Math.min(...candidates);
}

function getEffectiveListingStatus(listing) {
  const rawStatus = String(listing?.status || '').toLowerCase();
  if (rawStatus && rawStatus !== 'available') return rawStatus;

  const deadline = getListingDeadlineTimestamp(listing);
  if (deadline != null && deadline <= Date.now()) return 'expired';

  return rawStatus || 'available';
}

function getListingLatLng(listing) {
  if (!listing) return null;
  const pairs = [];
  if (listing.coords_lat != null && listing.coords_lng != null) {
    pairs.push([listing.coords_lat, listing.coords_lng]);
  }
  if (listing.coords && listing.coords.lat != null && listing.coords.lng != null) {
    pairs.push([listing.coords.lat, listing.coords.lng]);
  }
  if (Array.isArray(listing.coordinates) && listing.coordinates.length >= 2) {
    pairs.push([listing.coordinates[1], listing.coordinates[0]]);
  }
  if (listing.lat != null && listing.lng != null) {
    pairs.push([listing.lat, listing.lng]);
  }
  if (listing.latitude != null && listing.longitude != null) {
    pairs.push([listing.latitude, listing.longitude]);
  }
  for (const [latRaw, lngRaw] of pairs) {
    const lat = Number(latRaw);
    const lng = Number(lngRaw);
    if (Number.isFinite(lat) && Number.isFinite(lng) && lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180) {
      return { lat, lng };
    }
  }
  return null;
}

function applyNormalizedListingCoords(copy) {
  if (!copy) return copy;
  const pin = getListingLatLng(copy);
  if (pin) {
    copy.coords = { lat: pin.lat, lng: pin.lng };
    copy.coords_lat = pin.lat;
    copy.coords_lng = pin.lng;
  } else if (copy.coords) {
    delete copy.coords;
  }
  return copy;
}

try {
  window.getEffectiveListingStatus = getEffectiveListingStatus;
  window.getListingLatLng = getListingLatLng;
} catch (_) {
  // Ignore non-browser contexts.
}

function dispatchFoodmapsAuthChanged() {
  try {
    window.dispatchEvent(new CustomEvent('foodmaps:auth_changed'));
  } catch (_) { /* ignore */ }
}
try {
  window.dispatchFoodmapsAuthChanged = dispatchFoodmapsAuthChanged;
} catch (_) { /* ignore */ }

class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { hasError: false, error: null };
  }

  static getDerivedStateFromError(error) {
    return { hasError: true, error };
  }

  componentDidCatch(error, errorInfo) {
    console.error('ErrorBoundary caught an error:', error, errorInfo.componentStack);
  }

  render() {
    if (this.state.hasError) {
      return (
        <div className="min-h-screen flex items-center justify-center bg-gray-50">
          <div className="text-center">
            <h1 className="text-2xl font-bold text-gray-900 mb-4">Something went wrong</h1>
            <p className="text-gray-600 mb-4">We're sorry, but something unexpected happened.</p>
            <button
              onClick={() => window.location.reload()}
              className="btn-primary"
            >
              Reload Page
            </button>
          </div>
        </div>
      );
    }

    return this.props.children;
  }
}

function App() {
  const [user, setUser] = React.useState(() => {
    try {
      const token = localStorage.getItem('auth_token') || localStorage.getItem('token');
      if (!token) {
        localStorage.removeItem('current_user');
        return null;
      }
      const stored = localStorage.getItem('current_user');
      return stored ? JSON.parse(stored) : null;
    } catch (_) {
      return null;
    }
  });
  const [listings, setListings] = React.useState([]);
  const [filteredListings, setFilteredListings] = React.useState([]);
  const [availableMaps, setAvailableMaps] = React.useState([{ key: 'public', label: 'Public map' }]);
  const [activeMap, setActiveMap] = React.useState(() => (
    (window.databaseService && window.databaseService.activeMap) || 'public'
  ));
  const [showAuthModal, setShowAuthModal] = React.useState(false);
  const [showForgotPasswordModal, setShowForgotPasswordModal] = React.useState(false);
  const [selectedListing, setSelectedListing] = React.useState(null);
  const [showDetailModal, setShowDetailModal] = React.useState(false);
  const [showAISearch, setShowAISearch] = React.useState(false);
  const [showFoodSearch, setShowFoodSearch] = React.useState(false);
  const [showDetailedModal, setShowDetailedModal] = React.useState(false);
  const [detailedListing, setDetailedListing] = React.useState(null);
  const [currentView, setCurrentView] = React.useState('map');
  // Every view starts at the top. All views share the window's scroll
  // position, so finishing a long form (Share Food) or closing the Admin
  // Panel after scrolling used to land back on the map scrolled to the
  // bottom: header off-screen, footer showing. Layout effect, so the reset
  // happens before paint instead of after a visible jump.
  React.useLayoutEffect(() => {
    window.scrollTo(0, 0);
  }, [currentView]);
  const [viewMode, setViewMode] = React.useState('map'); // 'map' or 'list'
  const [userLocation, setUserLocation] = React.useState(null);
  // When set, listings are filtered to filters.distance miles of this origin.
  const [areaSearch, setAreaSearch] = React.useState(null); // { lat, lng, label, zip? }
  const [zipInput, setZipInput] = React.useState('');
  const [zipSearching, setZipSearching] = React.useState(false);
  const [zipError, setZipError] = React.useState('');
  const [showZipPopup, setShowZipPopup] = React.useState(false);
  const [schedules, setSchedules] = React.useState([]);
  const [activeTasks, setActiveTasks] = React.useState([]);
  const [databaseConnected, setDatabaseConnected] = React.useState(false);
  const [showUserPortal, setShowUserPortal] = React.useState(false);
  const [showOnboarding, setShowOnboarding] = React.useState(false);
  const [showStoreMenu, setShowStoreMenu] = React.useState(false);
  const [showStorePortal, setShowStorePortal] = React.useState(false);
  const [selectedStoreId, setSelectedStoreId] = React.useState(null);
  const [showConfirmationModal, setShowConfirmationModal] = React.useState(false);
  const [pendingClaimId, setPendingClaimId] = React.useState(null);
  const [showClaimConfirmationModal, setShowClaimConfirmationModal] = React.useState(false);
  const [pendingClaimListing, setPendingClaimListing] = React.useState(null);
  const [showUserProfile, setShowUserProfile] = React.useState(false);
  const [userProfileInitialTab, setUserProfileInitialTab] = React.useState('account');
  const [showDistributionMap, setShowDistributionMap] = React.useState(false);
  const [pendingSharedCenterId, setPendingSharedCenterId] = React.useState(null);
  const [showStoreOwnerDashboard, setShowStoreOwnerDashboard] = React.useState(false);
  const [showMessageSupport, setShowMessageSupport] = React.useState(false);
  const [showDonationScheduler, setShowDonationScheduler] = React.useState(false);
  const [showFeedbackModal, setShowFeedbackModal] = React.useState(false);
  const [showDonorImpact, setShowDonorImpact] = React.useState(false);
  const [showDietaryPreferences, setShowDietaryPreferences] = React.useState(false);
  const [showFavoritesPanel, setShowFavoritesPanel] = React.useState(false);
  // Pickup photo-check flow is disabled.
  const [showTutorial, setShowTutorial] = React.useState(false);
  const [showSafetyCenter, setShowSafetyCenter] = React.useState(false);
  const [showPickupReminders, setShowPickupReminders] = React.useState(false);
  const [showSmartNotifications, setShowSmartNotifications] = React.useState(false);
  const [showStorageCoach, setShowStorageCoach] = React.useState(false);
  const [storageCoachListing, setStorageCoachListing] = React.useState(null);
  const [showSpoilageAlerts, setShowSpoilageAlerts] = React.useState(false);
  const [showMealSuggestions, setShowMealSuggestions] = React.useState(false);
  const [showSMSConsent, setShowSMSConsent] = React.useState(false);
  const [filters, setFilters] = React.useState({
    category: 'all',
    status: 'available',
    distance: 25,
    perishability: 'all'
  });
  // Phone modal state and helper
  const [phoneModalOpen, setPhoneModalOpen] = React.useState(false);
  const phoneResolveRef = React.useRef(null);
  const phoneInitialRef = React.useRef('');
  // Alert modal state
  const [alertOpen, setAlertOpen] = React.useState(false);
  const [alertData, setAlertData] = React.useState({ title: 'Notice', message: '', variant: 'default' });
  const alertResolveRef = React.useRef(null);

  React.useEffect(() => {
    try {
      if (typeof window.hideBootLoader === 'function') {
        window.hideBootLoader();
      } else {
        const rootEl = document.getElementById('root');
        if (rootEl) {
          rootEl.classList.remove('app-root--hidden');
        }
      }
    } catch (_) {
      // Ignore loader cleanup failures.
    }
  }, []);

  // One-shot flags from landing.html Nouri redirects
  React.useEffect(() => {
    try {
      if (sessionStorage.getItem('nouri_open_auth') === '1') {
        sessionStorage.removeItem('nouri_open_auth');
        setShowAuthModal(true);
      }
      const initialView = sessionStorage.getItem('nouri_initial_view');
      if (initialView) {
        sessionStorage.removeItem('nouri_initial_view');
        const allowed = new Set([
          'map', 'create', 'bulk-create', 'dashboard', 'dispatch', 'admin',
        ]);
        if (allowed.has(initialView)) {
          setCurrentView(initialView);
        }
      }
    } catch (_) { /* ignore */ }
  }, []);

  const requestPhone = React.useCallback(() => {
    return new Promise((resolve) => {
      phoneResolveRef.current = resolve;
      try {
        const stored = JSON.parse(localStorage.getItem('current_user') || 'null');
        phoneInitialRef.current = stored && stored.phone ? String(stored.phone) : '';
      } catch (_) { phoneInitialRef.current = ''; }
      setPhoneModalOpen(true);
    });
  }, []);

  const handlePhoneClose = React.useCallback(() => {
    setPhoneModalOpen(false);
    if (phoneResolveRef.current) {
      try { phoneResolveRef.current(false); } catch (_) { }
      phoneResolveRef.current = null;
    }
  }, []);

  const handlePhoneSubmit = React.useCallback(async (phone) => {
    try {
      await window.userAPI.updatePhone(phone);
      try {
        const cuRaw = localStorage.getItem('current_user');
        if (cuRaw) {
          const cu = JSON.parse(cuRaw);
          cu.phone = phone;
          localStorage.setItem('current_user', JSON.stringify(cu));
        }
      } catch (_) { }
      setPhoneModalOpen(false);
      if (phoneResolveRef.current) {
        try { phoneResolveRef.current(true); } catch (_) { }
        phoneResolveRef.current = null;
      }
    } catch (e) {
      if (typeof window.showAlert === 'function') {
        window.showAlert('Failed to save phone number. Please try again.', { title: 'Error', variant: 'error' });
      }
      throw e;
    }
  }, []);

  React.useEffect(() => {
    try {
      // No mock callback - prefer real database-backed listings

      // Check for hash parameter to set initial view
      if (window.location.hash === '#create') {
        setCurrentView('create');
        // Clear the hash to avoid confusion
        window.history.replaceState(null, null, window.location.pathname);
      }

      // Allow direct launch into the same tutorial opened from the header.
      const params = new URLSearchParams(window.location.search || '');
      if (params.get('tutorial') === '1') {
        setTimeout(() => {
          if (typeof TutorialMode !== 'undefined') {
            setShowTutorial(true);
          }
        }, 400);

        params.delete('tutorial');
        const nextQuery = params.toString();
        const nextUrl = `${window.location.pathname}${nextQuery ? `?${nextQuery}` : ''}${window.location.hash || ''}`;
        window.history.replaceState(null, null, nextUrl);
      }

      // Admin deep link: /?tab=impact&dateFilter=current-week opens the admin
      // panel on Impact Data (openAdminPanel verifies admin access first).
      if (params.get('tab') === 'impact' && localStorage.getItem('auth_token')) {
        setTimeout(() => window.openAdminPanel && window.openAdminPanel(), 600);
      }

      // Public share links: /?center=<id> works for guests and signed-in users.
      const sharedCenterId = params.get('center');
      if (sharedCenterId) {
        setPendingSharedCenterId(sharedCenterId);
        setShowDistributionMap(true);
      }

      // Ensure DOM is ready before manipulating elements
      if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initializeApp);
      } else {
        initializeApp();
      }

      return () => { };
    } catch (error) {
      console.error('App initialization error:', error);
    }
  }, []);

  // Maps the viewer can switch between (public + private community maps).
  // Reloaded on sign-in/out and after joining a community.
  React.useEffect(() => {
    let cancelled = false;
    const loadMaps = async () => {
      try {
        const token = localStorage.getItem('auth_token') || localStorage.getItem('token');
        const response = await fetch('/api/maps', {
          headers: token ? { 'Authorization': `Bearer ${token}` } : {}
        });
        if (!response.ok || cancelled) return;
        const data = await response.json();
        const maps = Array.isArray(data.maps) && data.maps.length
          ? data.maps
          : [{ key: 'public', label: 'Public map' }];
        if (cancelled) return;
        setAvailableMaps(maps);
        window.foodmapsAvailableMaps = maps;
        const current = (window.databaseService && window.databaseService.activeMap) || 'public';
        if (!maps.some((m) => m.key === current)) {
          window.databaseService?.setActiveMap('public');
          setActiveMap('public');
          initializeApp();
        }
      } catch (e) {
        console.warn('Failed to load maps:', e);
      }
    };
    const handleReset = () => setActiveMap('public');
    loadMaps();
    window.addEventListener('foodmaps:communities_changed', loadMaps);
    window.addEventListener('foodmaps:auth_changed', loadMaps);
    window.addEventListener('foodmaps:active_map_reset', handleReset);
    return () => {
      cancelled = true;
      window.removeEventListener('foodmaps:communities_changed', loadMaps);
      window.removeEventListener('foodmaps:auth_changed', loadMaps);
      window.removeEventListener('foodmaps:active_map_reset', handleReset);
    };
  }, [user?.id]);

  const handleMapChange = React.useCallback((key) => {
    window.databaseService?.setActiveMap(key);
    setActiveMap(key);
    setSelectedListing(null);
    initializeApp();
  }, []);

  // Auto-show tutorial for new users on login/signup
  React.useEffect(() => {
    if (user) {
      try {
        const tutorialCompleted = localStorage.getItem('tutorial_completed');
        const tutorialShown = sessionStorage.getItem('tutorial_shown_this_session');

        // Show tutorial if:
        // 1. User has never completed it AND
        // 2. Haven't shown it in this session (to avoid showing twice on page refresh)
        if (!tutorialCompleted && !tutorialShown && typeof TutorialMode !== 'undefined') {
          // Small delay to ensure components are loaded
          setTimeout(() => {
            setShowTutorial(true);
            sessionStorage.setItem('tutorial_shown_this_session', 'true');
          }, 1500); // 1.5 second delay for smoother UX
        }
      } catch (e) {
        console.error('Error checking tutorial status', e);
      }
    }
  }, [user]);

  // Validate JWT token on mount - must run after showAuthModal state is ready
  React.useEffect(() => {
    // Add a small delay to ensure React state is fully initialized
    const timeoutId = setTimeout(() => {
      try {
        const token = localStorage.getItem('auth_token');
        console.log('Validating token on mount:', token ? `Token found (length: ${token.length})` : 'No token');

        if (!token || token.trim() === '') {
          console.log('No token to validate - user not logged in');
          return;
        }

        const validation = validateToken(token);
        console.log('Token validation result:', validation);

        if (!validation.valid && !validation.isEmpty) {
          // Token exists but is invalid or expired
          console.warn(`Token validation failed: ${validation.reason} - clearing auth and showing modal`);
          handleTokenExpired({ showAlert: validation.reason === 'expired' });
        } else if (validation.valid && !validation.isEmpty) {
          console.log('Token is valid');
        }
      } catch (e) {
        console.error('Error validating token on mount', e);
      }
    }, 100);

    return () => clearTimeout(timeoutId);
  }, [validateToken, handleTokenExpired]);

  // Track user activity - update last_active timestamp periodically
  React.useEffect(() => {
    if (!user || !user.id) return;

    const updateActivity = async () => {
      try {
        const token = localStorage.getItem('auth_token');
        if (!token) return;

        await fetch(`/api/users/${user.id}/activity`, {
          method: 'POST',
          headers: {
            'Authorization': `Bearer ${token}`
          }
        });
      } catch (err) {
        // Silent fail - this is not critical
        console.debug('Activity update failed:', err);
      }
    };

    // Update immediately
    updateActivity();

    // Then update every 5 minutes while user is active
    const interval = setInterval(updateActivity, 5 * 60 * 1000);

    return () => clearInterval(interval);
  }, [user]);

  // Refetch listings once user/auth is known to include relevant claimed items
  React.useEffect(() => {
    const refreshForUser = async () => {
      try {
        const dbListings = await (window.databaseService && window.databaseService.fetchListingsArray ? window.databaseService.fetchListingsArray() : []);
        if (Array.isArray(dbListings)) {
          // Normalize status to lowercase etc. (reuse normalize from init)
          const normalizeListing = (item) => {
            if (!item) return item;
            const copy = { ...item };
            copy.status = (copy.status || '').toString().toLowerCase();
            applyNormalizedListingCoords(copy);
            copy.id = copy.id || copy.objectId || copy._id || copy.listing_id;
            return copy;
          };
          const normalized = dbListings.map(normalizeListing).filter(l => l && l.id);
          setListings(normalized);
          // Do NOT set filteredListings here; the filter effect (keyed on
          // [listings, filters, user]) is the single source of truth and will
          // apply the correct status/role filters. Setting the unfiltered list
          // here causes a brief flash of all listings before they get filtered.
        }
      } catch (e) {
        console.warn('Refresh listings after user hydration failed', e);
      }
    };
    // Only refetch when we have a user or a token present
    try {
      const token = localStorage.getItem('auth_token');
      if (user || token) {
        refreshForUser();
      }
    } catch (_) {
      if (user) refreshForUser();
    }

    // Also re-fetch whenever something else in the app (e.g. the AI
    // chatbot performing a claim/cancel/post) signals listings changed,
    // so cards stop showing 'Claim' on freshly-claimed items.
    const handler = (ev) => {
      // Apply an optimistic local patch FIRST so the UI updates instantly,
      // then re-fetch from the server to reconcile authoritative state.
      try {
        const detail = ev && ev.detail;
        const acts = (detail && Array.isArray(detail.actions)) ? detail.actions : [];
        if (acts.length && user && user.id != null) {
          const patches = new Map(); // listing_id -> {status, recipient_id?}
          for (const a of acts) {
            if (!a || !a.listing_id) continue;
            const lid = String(a.listing_id);
            if (a.tool === 'claim_listing') {
              patches.set(lid, { status: 'pending_confirmation', recipient_id: user.id });
            } else if (a.tool === 'confirm_claim') {
              patches.set(lid, { status: 'claimed', recipient_id: user.id });
            } else if (a.tool === 'cancel_claim') {
              patches.set(lid, { status: 'available', recipient_id: null });
            }
          }
          if (patches.size) {
            setListings(prev => prev.map(l => {
              const patch = patches.get(String(l.id));
              return patch ? { ...l, ...patch } : l;
            }));
            // Mirror into databaseService snapshot too so any consumer
            // reading window.databaseService.listings sees the patch.
            try {
              if (window.databaseService && Array.isArray(window.databaseService.listings)) {
                window.databaseService.listings = window.databaseService.listings.map(l => {
                  const patch = patches.get(String(l.id));
                  return patch ? { ...l, ...patch } : l;
                });
              }
            } catch (_) { /* ignore */ }
          }
        }
      } catch (_) { /* ignore */ }

      // If the AI just posted a new listing, switch to the map view and
      // fly to that listing so the user gets unmistakable visual proof
      // that their post is on the map. This addresses the very common
      // complaint "I posted but I don't see it on the map" — the listing
      // was always there, but the user wasn't centered on it.
      let postedListingId = null;
      let postedCoords = null;
      try {
        const detail = ev && ev.detail;
        const acts = (detail && Array.isArray(detail.actions)) ? detail.actions : [];
        for (const a of acts) {
          if (a && a.ok && a.tool === 'post_food_listing' && a.listing_id != null) {
            postedListingId = String(a.listing_id);
            // Capture the coords directly from the tool result so we can
            // fly the map even if the follow-up refreshForUser() call
            // fails (network blip, expired token, etc.).
            if (a.coords_lat != null && a.coords_lng != null) {
              const lat = parseFloat(a.coords_lat);
              const lng = parseFloat(a.coords_lng);
              if (Number.isFinite(lat) && Number.isFinite(lng)) {
                postedCoords = { lat, lng };
              }
            }
            break;
          }
        }
      } catch (_) { /* ignore */ }
      if (postedListingId) {
        try {
          setCurrentView('map');
          setViewMode('map');
        } catch (_) { /* ignore */ }
      }

      try {
        const token = localStorage.getItem('auth_token');
        if (user || token) {
          const flyToPostedListing = () => {
            if (!postedListingId) return;
            try {
              // Prefer coords from the cache (the listing has been refetched
              // by now), but fall back to the coords the AI tool returned
              // directly. This guarantees the fly-to works even when the
              // refetch failed.
              let lat = null, lng = null;
              const arr = (window.databaseService && Array.isArray(window.databaseService.listings))
                ? window.databaseService.listings : [];
              const found = arr.find(l => l && String(l.id) === postedListingId);
              if (found && found.coords_lat != null && found.coords_lng != null) {
                lat = parseFloat(found.coords_lat);
                lng = parseFloat(found.coords_lng);
              } else if (postedCoords) {
                lat = postedCoords.lat;
                lng = postedCoords.lng;
              }
              if (lat != null && lng != null && Number.isFinite(lat) && Number.isFinite(lng)) {
                window.dispatchEvent(new CustomEvent('foodmaps:fly_to', {
                  detail: { lat, lng, listing_id: postedListingId },
                }));
              }
            } catch (_) { /* ignore */ }
          };
          (async () => {
            try { await refreshForUser(); } catch (_) { /* ignore */ }
            flyToPostedListing();
          })();
          // Second refetch ~800ms later: gives the backend time to flush
          // any post-commit work (e.g. SMS Timer, audit row) and protects
          // against the case where the first refetch races the commit and
          // returns stale data, leaving the listing showing as available.
          setTimeout(() => {
            (async () => {
              try { await refreshForUser(); } catch (_) { /* ignore */ }
              flyToPostedListing();
            })();
          }, 800);
        }
      } catch (_) { /* ignore */ }
    };
    window.addEventListener('foodmaps:listings_changed', handler);
    return () => window.removeEventListener('foodmaps:listings_changed', handler);
  }, [user]);

  // The AI chatbot dispatches `foodmaps:show_map` when its show_map tool
  // succeeds. Flip the active view back to the interactive map so the user
  // sees what they asked for.
  React.useEffect(() => {
    const handler = () => {
      try {
        setCurrentView('map');
        setViewMode('map');
      } catch (_) { /* ignore */ }
    };
    window.addEventListener('foodmaps:show_map', handler);
    return () => window.removeEventListener('foodmaps:show_map', handler);
  }, []);

  // Publish SPA page context so Nouri chat can send accurate guide_state.path.
  React.useEffect(() => {
    const PAGE_CONTEXT = {
      map: { pageKey: 'find', path: '/find' },
      create: { pageKey: 'share', path: '/share' },
      'bulk-create': { pageKey: 'share', path: '/share/bulk' },
      dashboard: { pageKey: 'dashboard', path: '/dashboard' },
      dispatch: { pageKey: 'dispatch', path: '/admin/distribution' },
      admin: { pageKey: 'admin', path: '/admin' },
      schedule: { pageKey: 'schedule', path: '/donations' },
      partners: { pageKey: 'partners', path: '/sponsors' },
      'food-rescue': { pageKey: 'find', path: '/find' },
      'meal-planning': { pageKey: 'meal-planning', path: '/recipes' },
      'ai-matching': { pageKey: 'find', path: '/find' },
      routes: { pageKey: 'routes', path: '/find' },
      emergency: { pageKey: 'emergency', path: '/contact' },
      nutrition: { pageKey: 'nutrition', path: '/recipes' },
      consumption: { pageKey: 'consumption', path: '/dashboard' },
    };
    const ctx = PAGE_CONTEXT[currentView] || { pageKey: currentView, path: `/${currentView}` };
    try {
      window.dispatchEvent(new CustomEvent('foodmaps:page_context', { detail: ctx }));
    } catch (_) { /* ignore */ }
  }, [currentView]);

  // Open claim confirmation modal when AI claim_listing succeeds.
  React.useEffect(() => {
    const handler = (ev) => {
      try {
        const detail = ev && ev.detail || {};
        const listingId = detail.listing_id;
        if (listingId == null) return;
        const listing = (listings || []).find((l) => l && String(l.id) === String(listingId));
        setPendingClaimId(listingId);
        setPendingClaimListing(listing || { id: listingId, title: detail.title || 'Listing' });
        setShowClaimConfirmationModal(true);
      } catch (_) { /* ignore */ }
    };
    window.addEventListener('foodmaps:open_claim_confirm', handler);
    return () => window.removeEventListener('foodmaps:open_claim_confirm', handler);
  }, [listings]);

  // Open listing detail modal when AI open_listing succeeds or a search card asks.
  React.useEffect(() => {
    const handler = (ev) => {
      try {
        const detail = ev && ev.detail || {};
        const listingId = detail.listing_id;
        if (listingId == null) return;
        const listing = (listings || []).find((l) => l && String(l.id) === String(listingId));
        if (typeof window.triggerListingDetailModal === 'function') {
          window.triggerListingDetailModal(listing || { id: listingId, title: detail.title || 'Listing' });
        }
      } catch (_) { /* ignore */ }
    };
    window.addEventListener('foodmaps:open_listing', handler);
    return () => window.removeEventListener('foodmaps:open_listing', handler);
  }, [listings]);

  // Generic UI navigation driven by the AI's navigate_ui tool. Lets the
  // assistant open and close pages, panels and modals on the user's
  // behalf (dashboard, dispatch, admin, favorites, …).
  React.useEffect(() => {
    const VIEW_TARGETS = new Set([
      'create', 'bulk-create', 'dashboard', 'dispatch', 'admin', 'driver',
      'schedule', 'partners', 'food-rescue', 'meal-planning', 'ai-matching',
      'routes', 'emergency', 'nutrition', 'consumption',
    ]);
    const OPEN_ACTIONS = new Set([
      'open', 'toggle', 'open_modal', 'toggle_modal', 'navigate',
      'open_map', 'open_assistant', 'expand_assistant',
    ]);
    const normalizeTarget = (detail) => {
      let raw = (detail.target || detail.path || '').toString().trim();
      if (raw.startsWith('/')) raw = raw.slice(1);
      const base = raw.split('?')[0].toLowerCase();
      const ALIASES = {
        share: 'create',
        find: 'map',
        list: 'map',
        'near-me': 'map',
        'bulk-upload': 'bulk-create',
        'request-food': 'request',
        settings: 'profile',
        login: 'login',
        signup: 'signup',
        'admin/distribution': 'dispatch',
        distribution: 'dispatch',
        donations: 'schedule',
        sponsors: 'partners',
        recipes: 'meal-planning',
        contact: 'emergency',
        admin: 'admin',
      };
      return ALIASES[base] || base;
    };
    const storeSharePrefill = (detail) => {
      try {
        const rawPath = (detail.path || detail.target || '').toString();
        const qIdx = rawPath.indexOf('?');
        const query = qIdx >= 0 ? rawPath.slice(qIdx + 1) : (detail.query || '');
        if (!query) return;
        const params = new URLSearchParams(query.startsWith('?') ? query.slice(1) : query);
        const prefill = {};
        params.forEach((val, key) => { if (val) prefill[key] = val; });
        if (Object.keys(prefill).length) {
          sessionStorage.setItem('nouri_share_prefill', JSON.stringify(prefill));
        }
      } catch (_) { /* ignore */ }
    };
    const handler = (event) => {
      try {
        const detail = event && event.detail || {};
        const action = (detail.action || 'open').toLowerCase();
        const target = normalizeTarget(detail);
        const isOpen = OPEN_ACTIONS.has(action);

        if (action === 'close' || action === 'close_modal' || action === 'close_assistant') {
          if (target === 'favorites') {
            setShowFavoritesPanel(false);
          } else {
            setCurrentView('map');
            setShowFavoritesPanel(false);
          }
          return;
        }

        if (!isOpen && !target) return;

        if (target === 'map' || target === 'open_map') {
          setCurrentView('map');
          setViewMode('map');
          return;
        }
        if (target === 'list') {
          setCurrentView('map');
          setViewMode('list');
          return;
        }
        if (target === 'favorites') {
          if (action === 'toggle' || action === 'toggle_modal') {
            setShowFavoritesPanel(prev => !prev);
          } else {
            setShowFavoritesPanel(true);
          }
          return;
        }
        if (target === 'profile' || target === 'settings') {
          if (window.openUserProfile) window.openUserProfile();
          return;
        }
        if (target === 'login' || target === 'signup') {
          if (window.openAuthModal) window.openAuthModal();
          return;
        }
        if (target === 'near-me' || target === 'find') {
          setCurrentView('map');
          setViewMode('map');
          window.dispatchEvent(new CustomEvent('nouri:open-chat', {
            detail: { message: 'Find food near me' },
          }));
          return;
        }
        if (target === 'listings') {
          const role = String(user?.role || '').toLowerCase();
          if (role === 'donor' || role === 'admin' || user?.is_admin === true) {
            setCurrentView('dashboard');
          } else {
            setCurrentView('map');
            setViewMode('list');
          }
          return;
        }
        if (target === 'request' || target === 'request-food') {
          window.dispatchEvent(new CustomEvent('nouri:open-chat', {
            detail: { message: 'I need to request food from the community' },
          }));
          return;
        }
        if (target === 'chat' || target === 'voice' || target === 'open_assistant' || target === 'expand_assistant') {
          window.dispatchEvent(new CustomEvent('nouri:open-chat', { detail: {} }));
          return;
        }
        if (target === 'admin' && window.openAdminPanel) {
          window.openAdminPanel();
          return;
        }
        // Recipient-facing AI feature modals. Each is mounted at the app
        // root and triggered by a window.openXXX() callback registered
        // earlier in this file. We honor open/toggle by invoking the
        // callback; close is handled by the modal's own onClose handler
        // (or the fallback above which sends the user back to the map).
        const AI_FEATURE_OPENERS = {
          'meal-suggestions':   () => window.openMealSuggestions && window.openMealSuggestions(),
          'spoilage-alerts':    () => window.openSpoilageAlerts && window.openSpoilageAlerts(),
          'storage-coach':      () => window.openStorageCoach && window.openStorageCoach(),
          'smart-notifications':() => window.openSmartNotifications && window.openSmartNotifications(),
          'pickup-reminders':   () => window.openPickupReminders && window.openPickupReminders(),
          'sms-consent':        () => window.openSMSConsent && window.openSMSConsent(),
          'bulk-upload':        () => { setCurrentView('bulk-create'); },
          'bulk-create':        () => { setCurrentView('bulk-create'); },
          'voice-search':       () => { window.location.href = '/voice-search.html'; },
        };
        if (AI_FEATURE_OPENERS[target]) {
          if (isOpen) {
            try { AI_FEATURE_OPENERS[target](); } catch (_) { /* ignore */ }
          }
          return;
        }
        if (target === 'create' || target === 'share') {
          storeSharePrefill(detail);
          setCurrentView('create');
          return;
        }
        if (VIEW_TARGETS.has(target)) {
          setCurrentView(target);
          return;
        }
        try {
          if (typeof console !== 'undefined' && console.warn) {
            console.warn('[foodmaps:navigate_ui] unknown target', target, detail);
          }
        } catch (_) { /* ignore */ }
      } catch (_) { /* ignore */ }
    };
    window.addEventListener('foodmaps:navigate_ui', handler);
    return () => window.removeEventListener('foodmaps:navigate_ui', handler);
  }, [user]);

  // Expose phone request helper globally
  React.useEffect(() => {
    window.requestPhone = requestPhone;
    return () => { delete window.requestPhone; };
  }, [requestPhone]);
  // Set when an alert logs the user out; closing that alert reloads the page.
  const logoutOnCloseRef = React.useRef(false);
  // Alert helper
  const showAlert = React.useCallback((message, opts = {}, logout) => {
    if (logout) {
      logoutOnCloseRef.current = true;
      localStorage.removeItem('auth_token');
      localStorage.removeItem('current_user');
      dispatchFoodmapsAuthChanged();
    }
    return new Promise((resolve) => {
      const { title = 'Notice', variant = 'default' } = opts || {};
      setAlertData({ title, message: String(message || ''), variant });
      alertResolveRef.current = resolve;
      setAlertOpen(true);
    });
  }, []);

  const handleAlertClose = React.useCallback(() => {
    setAlertOpen(false);
    if (logoutOnCloseRef.current) {
      logoutOnCloseRef.current = false;
      localStorage.removeItem('auth_token');
      localStorage.removeItem('current_user');
      dispatchFoodmapsAuthChanged();
      window.location.reload();
    }
    if (alertResolveRef.current) {
      try { alertResolveRef.current(true); } catch (_) { }
      alertResolveRef.current = null;
    }
  }, []);

  // Expose globally
  React.useEffect(() => {
    window.showAlert = showAlert;
    return () => { delete window.showAlert; };
  }, [showAlert]);

  // Parse JWT token
  const parseJwt = React.useCallback((token) => {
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
  }, []);

  // Validate JWT token
  const validateToken = React.useCallback((token) => {
    if (!token || typeof token !== 'string' || token.trim() === '') {
      return { valid: true, isEmpty: true }; // Empty is valid state (not logged in)
    }

    const payload = parseJwt(token);
    if (!payload) {
      return { valid: false, isEmpty: false, reason: 'malformed' }; // Malformed token
    }

    // Check expiration
    if (payload.exp) {
      const now = Math.floor(Date.now() / 1000);
      if (payload.exp < now) {
        return { valid: false, isEmpty: false, reason: 'expired' }; // Expired token
      }
    }

    return { valid: true, isEmpty: false }; // Valid token
  }, [parseJwt]);

  // Handle expired/invalid token
  const handleTokenExpired = React.useCallback((options = {}) => {
    const hadStoredToken = Boolean(localStorage.getItem('auth_token'));
    const showAlert = options.showAlert !== false && hadStoredToken;
    console.log('Token expired or invalid - clearing authentication');
    // Clear all auth-related localStorage immediately
    localStorage.removeItem('auth_token');
    localStorage.removeItem('current_user');
    // Clear any claimed listings cache
    const keys = Object.keys(localStorage);
    keys.forEach(key => {
      if (key.startsWith('my_claimed_ids:')) {
        localStorage.removeItem(key);
      }
    });
    // Clear user state
    setUser(null);
    dispatchFoodmapsAuthChanged();
    // Show auth modal
    setShowAuthModal(true);
    // Show alert (use setTimeout to ensure it runs after state updates)
    setTimeout(() => {
      if (!showAlert) return;
      if (typeof window.showAlert === 'function') {
        window.showAlert('Your session has expired. Please sign in again.', {
          title: 'Session Expired',
          variant: 'error'
        });
      }
    }, 100);
  }, []);

  // Expose globally for API error handling
  React.useEffect(() => {
    window.handleTokenExpired = handleTokenExpired;
    return () => { delete window.handleTokenExpired; };
  }, [handleTokenExpired]);

  const initializeApp = async () => {
    try {
      console.log('Initializing Do Good Food Maps app...');

      // Always initialize mock data first with error handling
      // let mockData = null;
      // try {
      //   if (typeof window.initializeAllMockData === 'function') {
      //     mockData = window.initializeAllMockData();
      //     console.log('Mock data initialized:', mockData);
      //   } else {
      //     console.log('Mock data initialization function not found, using fallback');
      //     // Ensure mock listings exist
      //     if (!window.databaseService.getListings || !Array.isArray(window.databaseService.getListings)) {
      //       window.databaseService.getListings = [];
      //     }
      //   }
      // } catch (mockError) {
      //   console.error('Error initializing mock data:', mockError);
      //   window.databaseService.getListings = [];
      // }

      // Initialize database service
      // Initialize database service connection state
      try {
        if (window.databaseService && typeof window.databaseService.isConnected !== 'undefined') {
          setDatabaseConnected(Boolean(window.databaseService.isConnected));
        }
      } catch (e) { /* ignore */ }

      // Load data from database (use snapshot fallback)
      try {
        const dbListings = await (window.databaseService && window.databaseService.fetchListingsArray ? window.databaseService.fetchListingsArray() : (typeof window.getListingsArray === 'function' ? window.getListingsArray() : []));
        const normalizeListing = (item) => {
          if (!item) return item;
          const copy = { ...item };
          copy.status = (copy.status || '').toString().toLowerCase();
          applyNormalizedListingCoords(copy);
          copy.id = copy.id || copy.objectId || copy._id || copy.listing_id;
          return copy;
        };

        const normalized = Array.isArray(dbListings) ? dbListings.map(item => normalizeListing(item)).filter(l => l && l.id) : [];
        setListings(normalized);
        // filteredListings is derived by the filter effect; don't set the
        // unfiltered list here or the UI will flash all listings before the
        // status/role filter narrows them down.
        console.log(`Loaded ${normalized.length} listings from database`);
      } catch (dbError) {
        console.error('Database error:', dbError);
        // Check if it's a token expiration error
        if (dbError && (dbError.message?.includes('401') || dbError.message?.includes('expired') || dbError.message?.includes('Invalid token'))) {
          if (typeof window.handleTokenExpired === 'function') {
            window.handleTokenExpired();
          }
          return;
        }
        if (typeof window.showAlert === 'function') {
          window.showAlert(
            'Could not load listings from the server. Check your connection and try refreshing.',
            { title: 'Connection problem', variant: 'error' }
          );
        }
        setListings([]);
      }

      // Initialize scheduling data
      if (typeof window.getMockSchedules === 'function') {
        const mockSchedules = window.getMockSchedules();
        setSchedules(mockSchedules);
      }

      if (typeof window.getMockTasks === 'function') {
        const mockTasks = window.getMockTasks();
        setActiveTasks(mockTasks);
      }

      // Check for selected food from landing page
      const selectedFood = localStorage.getItem('selectedFood');
      if (selectedFood) {
        try {
          const food = JSON.parse(selectedFood);
          setSelectedListing(food);
          setShowDetailModal(true);
          localStorage.removeItem('selectedFood');
        } catch (error) {
          console.error('Error parsing selected food:', error);
        }
      }

      // Restore saved ZIP, else detect from geolocation, else use Bay Area default.
      const DEFAULT_ZIP = '94103';
      const applyZipResult = (result, persist) => {
        if (!result) return false;
        setZipInput(result.zip);
        setUserLocation({ lat: result.lat, lng: result.lng });
        setAreaSearch({
          lat: result.lat,
          lng: result.lng,
          zip: result.zip,
          label: result.place_name || result.zip
        });
        if (persist) {
          try { localStorage.setItem('search_area_zip', result.zip); } catch (_) { /* ignore */ }
        }
        try {
          window.dispatchEvent(new CustomEvent('foodmaps:fly_to', {
            detail: { lat: result.lat, lng: result.lng, zoom: 11 }
          }));
        } catch (_) { /* ignore */ }
        return true;
      };

      const initSearchArea = async () => {
        try {
          const savedZip = localStorage.getItem('search_area_zip');
          if (savedZip && typeof window.geocodeZip === 'function') {
            const result = await window.geocodeZip(savedZip);
            if (applyZipResult(result, false)) return;
          }
        } catch (_) { /* ignore */ }

        const applyDefault = async () => {
          if (typeof window.geocodeZip === 'function') {
            const result = await window.geocodeZip(DEFAULT_ZIP);
            if (applyZipResult(result, true)) return;
          }
          setZipInput(DEFAULT_ZIP);
          setUserLocation({ lat: 37.7749, lng: -122.4194 });
          setAreaSearch({
            lat: 37.7749,
            lng: -122.4194,
            zip: DEFAULT_ZIP,
            label: DEFAULT_ZIP
          });
        };

        if (navigator.geolocation && typeof window.reverseGeocodeZip === 'function') {
          navigator.geolocation.getCurrentPosition(
            async (position) => {
              try {
                const result = await window.reverseGeocodeZip(
                  position.coords.latitude,
                  position.coords.longitude
                );
                if (applyZipResult(result, true)) return;
              } catch (_) { /* ignore */ }
              await applyDefault();
            },
            async () => { await applyDefault(); },
            { timeout: 8000 }
          );
        } else {
          await applyDefault();
        }
      };

      initSearchArea();

      // Start agent orchestrator with guaranteed data
      setTimeout(() => {
        if (window.agentOrchestrator && !window.agentOrchestrator.isRunning) {
          console.log('Starting AI Agent Orchestrator...');
          window.agentOrchestrator.start();
        }
      }, 1000);

    } catch (error) {
      console.error('Error in app initialization:', error);
    }
  };

  React.useEffect(() => {
    try {
      if (!Array.isArray(listings)) {
        console.log('Listings is not an array:', listings);
        setFilteredListings([]);
        return;
      }

      const role = String(user?.role || '').toLowerCase();
      const getUid = () => {
        try {
          if (user && user.id != null) return String(user.id);
          const cu = JSON.parse(localStorage.getItem('current_user') || 'null');
          return cu && (cu.id != null || cu.user_id != null || cu.sub != null) ? String(cu.id ?? cu.user_id ?? cu.sub) : null;
        } catch (_) { return null; }
      };
      const uid = getUid();
      const getDonorId = (l) => {
        try { const v = (l?.donor_id ?? l?.donorId ?? l?.owner_id ?? l?.ownerId ?? (l?.donor && l?.donor.id)); return v != null ? String(v) : null; } catch { return null; }
      };
      const getRecipientId = (l) => {
        try { const v = (l?.recipient_id ?? l?.recipientId ?? (l?.recipient && l?.recipient.id)); return v != null ? String(v) : null; } catch { return null; }
      };

      const statusFilter = String(filters.status || 'available').toLowerCase();

      // Start with category/perishability filters only
      let base = listings.filter(l => {
        if (!l) return false;
        if (filters.category !== 'all' && l.category !== filters.category) return false;
        if (filters.perishability !== 'all' && l.perishability !== filters.perishability) return false;
        return true;
      });

      const isOwnedByDonor = (l) => uid && getDonorId(l) === uid;
      const isClaimedByMe = (l) => {
        const ridMatches = uid && getRecipientId(l) === uid;
        if (ridMatches) return true;
        try {
          const key = `my_claimed_ids:${uid}`;
          const arr = JSON.parse(localStorage.getItem(key) || '[]');
          return Array.isArray(arr) && arr.includes(String(l.id));
        } catch (_) { return false; }
      };
      const statusOf = (l) => getEffectiveListingStatus(l);
      const isClaimedStatus = (s) => s === 'claimed' || s === 'pending_confirmation';

      // Recipients should never see expired listings.
      if (role === 'recipient') {
        base = base.filter(l => statusOf(l) !== 'expired');
      }

      if (statusFilter === 'available') {
        const availableOnly = base.filter(l => statusOf(l) === 'available');
        // Union in relevant claimed items based on role
        let extras = [];
        if (role === 'donor') {
          // A donor should always see every listing they posted, regardless
          // of status — including expired ones — so they can manage them
          // from the map. Otherwise a freshly-created listing whose pickup
          // window slipped past `Date.now()` (timezone drift, slow render,
          // etc.) silently disappears from the donor's own map.
          extras = base.filter(l => isOwnedByDonor(l));
        } else if (role === 'recipient') {
          extras = base.filter(l => isClaimedStatus(statusOf(l)) && isClaimedByMe(l));
        }
        // Merge without duplicates by id
        const byId = new Map();
        for (const l of availableOnly) byId.set(String(l.id), l);
        for (const l of extras) byId.set(String(l.id), l);
        base = Array.from(byId.values());
      } else {
        // statusFilter === 'all' — hide irrelevant claimed based on role
        base = base.filter(l => {
          const s = statusOf(l);
          // Donors keep full visibility into everything they posted.
          if (role === 'donor' && isOwnedByDonor(l)) return true;
          if (!isClaimedStatus(s)) return true;
          if (role === 'donor') return isOwnedByDonor(l);
          if (role === 'recipient') return isClaimedByMe(l);
          // unauth/other roles: hide claimed
          return false;
        });
      }

      console.log(`Filtering listings: ${listings.length} total -> ${base.length} filtered (status=${statusFilter}, role=${role}, uid=${uid})`);

      // Sort by urgency - critical items first
      base.sort((a, b) => {
        const getUrgencyScore = (listing) => {
          const expiryField = listing.expiration_date ? 'expiration_date' : 'pickup_window_end';
          const expirationDate = listing[expiryField];
          if (!expirationDate) return 999; // No expiration = lowest priority for sorting

          const now = new Date();
          const expiry = (typeof window.parseListingTime === 'function'
            ? window.parseListingTime(expirationDate, expiryField)
            : new Date(expirationDate)) || new Date(expirationDate);
          const diffHours = (expiry - now) / (1000 * 60 * 60);

          if (diffHours <= 0) return 1000; // Expired = lowest priority

          const perishability = listing.perishability || 'medium';
          let urgency = 0;

          // Calculate urgency score (lower is more urgent)
          if (perishability === 'high') {
            if (diffHours < 2) urgency = 1;        // Critical
            else if (diffHours < 6) urgency = 2;   // High
            else if (diffHours < 24) urgency = 3;  // Medium
            else urgency = 4;                       // Low
          } else if (perishability === 'medium') {
            if (diffHours < 6) urgency = 2;
            else if (diffHours < 24) urgency = 3;
            else urgency = 4;
          } else { // low perishability
            if (diffHours < 24) urgency = 3;
            else urgency = 4;
          }

          return urgency;
        };

        const scoreA = getUrgencyScore(a);
        const scoreB = getUrgencyScore(b);

        // Sort by urgency score (lower score = more urgent = appears first)
        return scoreA - scoreB;
      });

      // Refine to a ZIP / "near me" search radius when the user has set one.
      if (areaSearch && Number.isFinite(Number(filters.distance))) {
        const maxMiles = Number(filters.distance);
        const originLat = Number(areaSearch.lat);
        const originLng = Number(areaSearch.lng);
        if (Number.isFinite(originLat) && Number.isFinite(originLng) && maxMiles > 0) {
          const R = 3959;
          const distMiles = (lat, lng) => {
            const dLat = (lat - originLat) * Math.PI / 180;
            const dLng = (lng - originLng) * Math.PI / 180;
            const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
              Math.cos(originLat * Math.PI / 180) * Math.cos(lat * Math.PI / 180) *
              Math.sin(dLng / 2) * Math.sin(dLng / 2);
            return R * 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
          };
          base = base.filter((l) => {
            const pin = getListingLatLng(l);
            if (!pin) return true;
            return distMiles(pin.lat, pin.lng) <= maxMiles;
          });
        }
      }

      setFilteredListings(base);
    } catch (error) {
      console.error('Error in filtering effect:', error);
      setFilteredListings([]);
    }
  }, [listings, filters, user, areaSearch]);

  const handleClaimListing = async (listingId) => {
    // Require auth
    if (!user) {
      setShowAuthModal(true);
      return;
    }

    const role = String(user.role || '').toLowerCase();
    if (role !== 'recipient') {
      if (typeof window.showAlert === 'function') window.showAlert('Only recipients can claim food.', { title: 'Not allowed', variant: 'error' });
      return;
    }

    // Ensure listing is available
    const listing = (listings || []).find(l => String(l.id) === String(listingId));
    const status = getEffectiveListingStatus(listing);
    if (status && status !== 'available') {
      const message = (status === 'claimed' || status === 'pending_confirmation')
        ? 'This listing has already been claimed.'
        : (status === 'expired'
          ? 'This listing has expired.'
          : 'This listing is not available to claim.');
      if (typeof window.showAlert === 'function') window.showAlert(message, { title: 'Unavailable', variant: 'error' });
      return;
    }

    // A donor who switches to recipient still can't claim food they posted.
    const ownerId = listing && (listing.donor_id ?? listing.donorId ?? (listing.donor && listing.donor.id));
    if (ownerId != null && user.id != null && String(ownerId) === String(user.id)) {
      if (typeof window.showAlert === 'function') window.showAlert("You posted this listing, so you can't claim it. To test claiming, use food posted by a different account.", { title: 'Your listing', variant: 'error' });
      return;
    }

    // Ensure token exists
    const token = localStorage.getItem('auth_token');
    if (!token) {
      setShowAuthModal(true);
      return;
    }

    try {
      // Ensure user has a phone number before claiming
      try {
        if (window.userAPI && typeof window.userAPI.getMeV2 === 'function') {
          const me = await window.userAPI.getMeV2();
          const phone = (me && me.phone) ? String(me.phone).trim() : '';
          if (!phone || phone.length < 7) {
            const ok = await requestPhone();
            if (!ok) {
              if (typeof window.showAlert === 'function') window.showAlert('A phone number is required to claim food.', { title: 'Phone required', variant: 'error' });
              return;
            }
          }
        }
      } catch (e) {
        console.warn('Phone precheck failed or unavailable; proceeding to server enforcement');
      }

      if (!window.listingAPI || typeof window.listingAPI.claim !== 'function') {
        throw new Error('Claim service is unavailable. Please refresh and try again.');
      }

      let updatedListing = null;
      try {
        const resp = await window.listingAPI.claim(listingId, user.id, { timeout: 10000 });
        if (!resp || resp.success !== true || !resp.listing) {
          const detail = (resp && (resp.detail || resp.message)) ? String(resp.detail || resp.message) : 'Failed to claim listing.';
          throw new Error(detail);
        }
        updatedListing = resp.listing;
      } catch (err) {
        // Surface helpful messages on auth/permission/network
        const msg = String(err?.message || '');
        if (/401|invalid token|session/i.test(msg)) {
          if (typeof window.showAlert === 'function') window.showAlert('Your session has expired. Please sign in again.', { title: 'Session expired', variant: 'error' });
          setShowAuthModal(true);
          return;
        }
        if (/403|not allowed|not authorized/i.test(msg)) {
          if (typeof window.showAlert === 'function') window.showAlert('You are not allowed to claim this listing.', { title: 'Not allowed', variant: 'error' });
          return;
        }
        if (/phone number required/i.test(msg)) {
          if (typeof window.showAlert === 'function') window.showAlert('A phone number is required to claim food.', { title: 'Phone required', variant: 'error' });
          return;
        }
        if (/already|not available|expired|own listing|not found|405|method not allowed/i.test(msg)) {
          if (typeof window.showAlert === 'function') window.showAlert(msg, { title: 'Unable to claim', variant: 'error' });
          return;
        }
        if (/timeout|abort/i.test(msg)) {
          if (typeof window.showAlert === 'function') window.showAlert('The server did not respond in time. Please try again.', { title: 'Timeout', variant: 'error' });
          return;
        }
        console.warn('listingAPI.claim failed:', err);
        if (typeof window.showAlert === 'function') window.showAlert('Failed to claim listing. Please try again.', { title: 'Error', variant: 'error' });
        return;
      }

      // Update client state from authoritative server response
      const updatedListings = listings.map(l => String(l.id) === String(listingId) ? ({ ...l, ...updatedListing, status: (updatedListing.status || 'pending_confirmation'), recipient_id: (updatedListing.recipient_id ?? user.id) }) : l);
      setListings(updatedListings);
      // filteredListings is updated by the filter effect (keyed on listings).
      // Don't bypass the filter here — it would briefly show non-matching items.
      // Sync snapshot so map and other globals see latest state
      try {
        if (window.databaseService && Array.isArray(window.databaseService.listings)) {
          const idx = window.databaseService.listings.findIndex(li => String(li.id) === String(listingId));
          if (idx !== -1) {
            window.databaseService.listings[idx] = { ...window.databaseService.listings[idx], status: (updatedListing.status || 'pending_confirmation'), recipient_id: (updatedListing.recipient_id ?? user.id) };
          }
        }
      } catch (_) { }

      // Always show confirmation modal for pending_confirmation status
      const needsConfirmation = updatedListing && (updatedListing.status === 'pending_confirmation' || updatedListing.needs_confirmation);

      if (needsConfirmation) {
        setPendingClaimId(listingId);
        setPendingClaimListing(listing);
        setShowClaimConfirmationModal(true);
        if (typeof window.showAlert === 'function') window.showAlert('Check your phone for confirmation code.', { title: 'Code Sent', variant: 'info' });
      } else {
        if (typeof window.showAlert === 'function') window.showAlert('Listing claimed successfully!', { title: 'Success', variant: 'success' });
      }
      // Persist a local record that this user claimed this listing (fallback if backend lacks recipient_id)
      try {
        const uid = String(user.id);
        const key = `my_claimed_ids:${uid}`;
        const arr = JSON.parse(localStorage.getItem(key) || '[]');
        if (!arr.includes(String(listingId))) {
          arr.push(String(listingId));
          localStorage.setItem(key, JSON.stringify(arr));
        }
      } catch (_) { }

      // Refresh listings from server to get updated status
      try {
        await initializeApp();
      } catch (e) {
        console.warn('Failed to refresh listings after claim:', e);
      }
    } catch (error) {
      console.error('Error claiming listing:', error);
      if (typeof window.showAlert === 'function') window.showAlert('Failed to claim listing. Please try again.', { title: 'Error', variant: 'error' });
    }
  };

  const handleSchedulePickup = (pickupData) => {
    const newSchedule = {
      id: `schedule_${Date.now()}`,
      type: 'pickup',
      listingId: pickupData.listingId,
      scheduledTime: pickupData.scheduledTime,
      driverId: pickupData.driverId,
      status: 'scheduled',
      priority: pickupData.priority || 'normal',
      estimatedDuration: pickupData.estimatedDuration || 30,
      createdAt: new Date().toISOString()
    };

    setSchedules(prev => [...prev, newSchedule]);
    console.log('Pickup scheduled:', newSchedule);
  };

  const handleScheduleDelivery = (deliveryData) => {
    const newSchedule = {
      id: `schedule_${Date.now()}`,
      type: 'delivery',
      listingId: deliveryData.listingId,
      recipientId: deliveryData.recipientId,
      scheduledTime: deliveryData.scheduledTime,
      driverId: deliveryData.driverId,
      status: 'scheduled',
      priority: deliveryData.priority || 'normal',
      estimatedDuration: deliveryData.estimatedDuration || 20,
      deliveryAddress: deliveryData.address,
      createdAt: new Date().toISOString()
    };

    setSchedules(prev => [...prev, newSchedule]);
    console.log('Delivery scheduled:', newSchedule);
  };

  const handleCreateTask = (taskData) => {
    const newTask = {
      id: `task_${Date.now()}`,
      type: taskData.type,
      pickupScheduleId: taskData.pickupScheduleId,
      deliveryScheduleId: taskData.deliveryScheduleId,
      driverId: taskData.driverId,
      status: 'pending',
      route: taskData.route,
      estimatedTime: taskData.estimatedTime,
      priority: taskData.priority,
      createdAt: new Date().toISOString()
    };

    setActiveTasks(prev => [...prev, newTask]);
    console.log('Task created:', newTask);
  };

  // Check for new user onboarding
  React.useEffect(() => {
    if (user && user.isNewUser && !user.onboardingCompleted) {
      setShowOnboarding(true);
    }
  }, [user]);

  const handleShowDetails = (listing) => {
    // If listing is pending confirmation and user is the claimant, show confirmation modal
    const listingStatus = String(listing.status || '').toLowerCase();

    // Check localStorage for claimed listings
    const isClaimedByMe = (() => {
      if (!user) return false;
      const userId = String(user.id);
      try {
        const key = `my_claimed_ids:${userId}`;
        const arr = JSON.parse(localStorage.getItem(key) || '[]');
        return Array.isArray(arr) && arr.includes(String(listing.id));
      } catch (_) {
        return false;
      }
    })();

    if (listingStatus === 'pending_confirmation' && user && isClaimedByMe) {
      setPendingClaimId(listing.id);
      setPendingClaimListing(listing);
      setShowClaimConfirmationModal(true);
      return;
    }
    setSelectedListing(listing);
    setShowDetailModal(true);
  };

  const calculateDistance = (lat1, lng1, lat2, lng2) => {
    const R = 3959; // Earth's radius in miles
    const dLat = (lat2 - lat1) * Math.PI / 180;
    const dLng = (lng2 - lng1) * Math.PI / 180;
    const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
      Math.sin(dLng / 2) * Math.sin(dLng / 2);
    const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
    return R * c; // Distance in miles
  };

  const flyMapTo = React.useCallback((lat, lng, zoom = 11) => {
    try {
      window.dispatchEvent(new CustomEvent('foodmaps:fly_to', {
        detail: { lat, lng, zoom }
      }));
    } catch (_) { /* ignore */ }
  }, []);

  const handleApplyZip = React.useCallback(async () => {
    const raw = String(zipInput || '').trim();
    setZipError('');
    if (!raw) {
      setZipError('Enter a ZIP code');
      return;
    }
    if (!/^\d{5}(-\d{4})?$/.test(raw.replace(/\s+/g, ''))) {
      setZipError('Enter a valid 5-digit ZIP');
      return;
    }
    if (typeof window.geocodeZip !== 'function') {
      setZipError('Location lookup unavailable');
      return;
    }
    setZipSearching(true);
    try {
      const result = await window.geocodeZip(raw);
      if (!result) {
        setZipError('ZIP not found. Try another code.');
        return;
      }
      setZipInput(result.zip);
      setUserLocation({ lat: result.lat, lng: result.lng });
      setAreaSearch({
        lat: result.lat,
        lng: result.lng,
        zip: result.zip,
        label: result.place_name || result.zip
      });
      try { localStorage.setItem('search_area_zip', result.zip); } catch (_) { /* ignore */ }
      flyMapTo(result.lat, result.lng, 11);
      setShowZipPopup(false);
    } catch (err) {
      console.error('ZIP lookup failed:', err);
      setZipError('Could not look up that ZIP');
    } finally {
      setZipSearching(false);
    }
  }, [zipInput, flyMapTo]);

  const handleUseMyLocation = React.useCallback(() => {
    setZipError('');
    if (!navigator.geolocation) {
      setZipError('Location not available in this browser');
      return;
    }
    setZipSearching(true);
    navigator.geolocation.getCurrentPosition(
      (position) => {
        const lat = position.coords.latitude;
        const lng = position.coords.longitude;
        setUserLocation({ lat, lng });
        setAreaSearch({ lat, lng, label: 'your location' });
        setZipInput('');
        try { localStorage.removeItem('search_area_zip'); } catch (_) { /* ignore */ }
        flyMapTo(lat, lng, 12);
        setZipSearching(false);
        setShowZipPopup(false);
      },
      (error) => {
        console.log('Geolocation error:', error);
        setZipError('Could not get your location');
        setZipSearching(false);
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  }, [flyMapTo]);

  const handleClearZip = React.useCallback(() => {
    setAreaSearch(null);
    setZipInput('');
    setZipError('');
    try { localStorage.removeItem('search_area_zip'); } catch (_) { /* ignore */ }
    if (navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        (position) => {
          setUserLocation({
            lat: position.coords.latitude,
            lng: position.coords.longitude
          });
        },
        () => setUserLocation({ lat: 37.7749, lng: -122.4194 })
      );
    } else {
      setUserLocation({ lat: 37.7749, lng: -122.4194 });
    }
    flyMapTo(37.7749, -122.4194, 10);
  }, [flyMapTo]);

  const getLocationsWithDistance = () => {
    if (!userLocation) return filteredListings;

    return filteredListings.map(listing => {
      const pin = getListingLatLng(listing);
      const distance = pin ? calculateDistance(
        userLocation.lat,
        userLocation.lng,
        pin.lat,
        pin.lng
      ) : 0;

      return {
        ...listing,
        distance
      };
    }).sort((a, b) => a.distance - b.distance);
  };

  // Make handlers available globally for map popup buttons
  React.useEffect(() => {
    window.handleClaimListing = handleClaimListing;
    window.handleShowDetails = handleShowDetails;
    window.showAISearch = () => {
      window.dispatchEvent(new CustomEvent('nouri:open-chat', {
        detail: { message: 'Help me find food near me' },
      }));
    };
    window.showFoodSearch = () => {
      window.dispatchEvent(new CustomEvent('nouri:open-chat', {
        detail: { message: 'Find food near me' },
      }));
    };
    // Allow nested components to trigger the auth modal
    window.openAuthModal = () => setShowAuthModal(true);

    //Allw nested components to trigger the auth modal
    window.showForgotPasswordModal = () => {
      setShowAuthModal(false);
      setShowForgotPasswordModal(true);
    };

    // Setup global detailed modal callback
    window.showDetailedModal = (listing) => {
      setDetailedListing(listing);
      setShowDetailedModal(true);
    };

    // Setup global store menu callback
    window.openStoreMenu = (storeId) => {
      setSelectedStoreId(storeId);
      setShowStoreMenu(true);
    };

    // Setup global user profile callback (optional tab: 'accessibility', etc.)
    window.openUserProfile = (tab) => {
      setUserProfileInitialTab(tab || 'account');
      setShowUserProfile(true);
    };

    // Setup distribution map callback
    window.openDistributionMap = () => {
      setShowDistributionMap(true);
    };

    // Setup store owner dashboard callback
    window.openStoreOwnerDashboard = () => {
      const role = String(user?.role || '').toLowerCase();
      if (!user || role !== 'store_owner') {
        if (typeof window.showAlert === 'function') {
          window.showAlert('Store owner access required.', { title: 'Access Denied', variant: 'error' });
        }
        return;
      }
      setShowStoreOwnerDashboard(true);
    };

    // Setup admin panel callback
    window.openAdminPanel = async () => {
      try {
        const token = localStorage.getItem('auth_token');
        if (!token) {
          if (typeof window.showAlert === 'function') {
            window.showAlert('Please sign in with an admin account.', { title: 'Access Denied', variant: 'error' });
          }
          return;
        }

        const response = await fetch('/api/admin/stats', {
          headers: {
            'Authorization': `Bearer ${token}`
          }
        });

        if (!response.ok) {
          if (typeof window.showAlert === 'function') {
            window.showAlert('Admin access required.', { title: 'Access Denied', variant: 'error' });
          }
          return;
        }

        setCurrentView('admin');
      } catch (_) {
        if (typeof window.showAlert === 'function') {
          window.showAlert('Unable to verify admin access right now.', { title: 'Access Denied', variant: 'error' });
        }
      }
    };

    // Setup message support callback
    window.openMessageSupport = () => {
      setShowMessageSupport(true);
    };

    // Setup donation scheduler callback
    window.openDonationScheduler = () => {
      setShowDonationScheduler(true);
    };

    // Setup feedback modal callback
    window.openFeedbackModal = () => {
      setShowFeedbackModal(true);
    };

    // Setup donor impact dashboard callback
    window.openDonorImpact = () => {
      setShowDonorImpact(true);
    };

    // Setup dietary preferences modal callback
    window.openDietaryPreferences = () => {
      setShowDietaryPreferences(true);
    };

    // Setup favorites panel callback
    window.openFavoritesPanel = () => {
      setShowFavoritesPanel(true);
    };

    // Pickup photo-check callbacks intentionally disabled.

    // Setup tutorial mode callback
    window.openTutorial = () => {
      if (typeof TutorialMode !== 'undefined') {
        setShowTutorial(true);
      } else {
        console.error('TutorialMode component not loaded');
        window.showAlert?.('Tutorial is not available at the moment. Please refresh the page.', {
          title: 'Error',
          variant: 'destructive'
        });
      }
    };

    // Setup safety center callback
    window.openSafetyCenter = () => {
      setShowSafetyCenter(true);
    };

    // Setup pickup reminders callback
    window.openPickupReminders = () => {
      setShowPickupReminders(true);
    };

    // Setup smart notifications callback
    window.openSmartNotifications = () => {
      setShowSmartNotifications(true);
    };

    // Setup storage coach callback
    window.openStorageCoach = (listing = null) => {
      setStorageCoachListing(listing);
      setShowStorageCoach(true);
    };

    // Setup spoilage alerts callback
    window.openSpoilageAlerts = () => {
      setShowSpoilageAlerts(true);
    };

    // Setup meal suggestions callback
    window.openMealSuggestions = () => {
      setShowMealSuggestions(true);
    };

    // Setup SMS consent callback
    window.openSMSConsent = () => {
      setShowSMSConsent(true);
    };

    // Setup listing detail modal trigger
    window.triggerListingDetailModal = (listing) => {
      setSelectedListing(listing);
      setShowDetailModal(true);
    };

    return () => {
      delete window.handleClaimListing;
      delete window.handleShowDetails;
      delete window.showAISearch;
      delete window.showFoodSearch;
      delete window.showDetailedModal;
      delete window.openStoreMenu;
      delete window.openAuthModal;
      delete window.openUserProfile;
      delete window.openDistributionMap;
      delete window.openStoreOwnerDashboard;
      delete window.openMessageSupport;
      delete window.openDonationScheduler;
      delete window.openFeedbackModal;
      delete window.openDonorImpact;
      delete window.openDietaryPreferences;
      delete window.openFavoritesPanel;
      // Pickup photo-check callbacks intentionally not registered.
      delete window.openTutorial;
      delete window.openSafetyCenter;
      delete window.openPickupReminders;
      delete window.openSmartNotifications;
      delete window.openStorageCoach;
      delete window.openSpoilageAlerts;
      delete window.openMealSuggestions;
      delete window.openSMSConsent;
      delete window.triggerListingDetailModal;
      delete window.openDietaryPreferences;
      delete window.triggerListingDetailModal;
    };
  }, [handleClaimListing, handleShowDetails, user]);

  React.useEffect(() => {
    if (!showMealSuggestions || !user) return;
    const mount = () => window.FoodMapsNouri?.mountRecipePanel('nouri-recipe-root');
    if (window.FoodMapsNouri?.mountWithRetry) {
      window.FoodMapsNouri.mountWithRetry(mount);
    } else {
      mount();
    }
  }, [showMealSuggestions, user?.id]);

  // Listen for listingDeleted events from any delete site (modal, admin, etc.)
  // and remove the listing from React state so the map and lists refresh
  // immediately without a full page reload.
  React.useEffect(() => {
    const onListingDeleted = (e) => {
      try {
        const id = e && e.detail && (e.detail.id != null ? e.detail.id : e.detail.listingId);
        if (id == null) return;
        setListings(prev => Array.isArray(prev)
          ? prev.filter(l => String(l && l.id) !== String(id))
          : prev);
        // Keep the global snapshot in sync for non-React consumers.
        try {
          if (window.databaseService && Array.isArray(window.databaseService.listings)) {
            window.databaseService.listings = window.databaseService.listings.filter(
              l => String(l && l.id) !== String(id)
            );
          }
        } catch (_) { /* ignore */ }
        // Nudge the map to redraw markers/bounds.
        try { if (window.recenterMap) window.recenterMap(); } catch (_) { /* ignore */ }
      } catch (err) {
        console.error('listingDeleted handler failed', err);
      }
    };
    const onListingUpdated = (e) => {
      try {
        const updated = e && e.detail;
        if (!updated || updated.id == null) return;
        setListings((prev) => Array.isArray(prev)
          ? prev.map((l) => (String(l && l.id) === String(updated.id) ? { ...l, ...updated } : l))
          : prev);
        try {
          if (window.databaseService && Array.isArray(window.databaseService.listings)) {
            window.databaseService.listings = window.databaseService.listings.map((l) => (
              String(l && l.id) === String(updated.id) ? { ...l, ...updated } : l
            ));
          }
        } catch (_) { /* ignore */ }
      } catch (err) {
        console.error('listingUpdated handler failed', err);
      }
    };
    window.addEventListener('listingDeleted', onListingDeleted);
    window.addEventListener('listingUpdated', onListingUpdated);
    return () => {
      window.removeEventListener('listingDeleted', onListingDeleted);
      window.removeEventListener('listingUpdated', onListingUpdated);
    };
  }, []);

  const handleCloseDetailedModal = () => {
    setShowDetailedModal(false);
    setDetailedListing(null);
  };

  const handleClaimFromModal = (listingId) => {
    handleCloseDetailedModal();
    handleClaimListing(listingId);
  };

  const handleUserUpdate = (updatedUser) => {
    setUser(updatedUser);
    localStorage.setItem('current_user', JSON.stringify(updatedUser));
  };

  // When active role changes, leave role-gated views the user can no longer use.
  React.useEffect(() => {
    const ROLE_GATED = {
      dispatch: ['dispatcher', 'admin'],
      routes: ['volunteer'],
      driver: ['driver', 'admin'],
      admin: ['admin'],
    };
    const handler = (event) => {
      const detail = event?.detail || {};
      const nextRole = String(detail.role || detail.user?.role || '').toLowerCase();
      const nextUser = detail.user || user;
      const isAdmin = nextUser?.is_admin === true || nextRole === 'admin';
      setCurrentView((prev) => {
        const allowed = ROLE_GATED[prev];
        if (!allowed) return prev;
        if (prev === 'admin' && isAdmin) return prev;
        if (allowed.includes(nextRole)) return prev;
        return 'map';
      });
    };
    window.addEventListener('roleChanged', handler);
    return () => window.removeEventListener('roleChanged', handler);
  }, [user]);

  const renderView = () => {
    const userIsAdmin = user?.is_admin === true || String(user?.role || '').toLowerCase() === 'admin';
    switch (currentView) {
      case 'create':
        return (
          <CreateListing
            user={user}
            onCancel={() => setCurrentView('map')}
            onSuccess={async () => {
              // Fetch latest listings from backend after creation
              try {
                if (window.listingAPI && window.listingAPI.getAll) {
                  const latestListings = await window.listingAPI.getAll();
                  if (Array.isArray(latestListings)) {
                    setListings(latestListings);
                    // filter effect will derive filteredListings from listings.
                  }
                }
              } catch (err) {
                console.error('Failed to refresh listings after creation', err);
              }
              // Ensure we go back to the map view and recenter to new listings
              setCurrentView('map');
              try {
                if (window.recenterMap) {
                  window.recenterMap();
                }
              } catch (e) {
                console.error('recenterMap call failed', e);
              }
            }}
          />
        );
      case 'bulk-create':
        return (
          <BulkListing
            user={user}
            onCancel={() => setCurrentView('map')}
            onSuccess={() => setCurrentView('map')}
          />
        );
      case 'dashboard':
        return (
          <Dashboard
            user={user}
            onViewChange={setCurrentView}
          />
        );
      case 'ai-matching':
        return (
          <AIMatching
            onClose={() => setCurrentView('map')}
          />
        );
      case 'routes':
        return (
          <VolunteerRoutes
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'dispatch':
        return (
          <DispatchDashboard
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'consumption':
        return (
          <ConsumptionTracker
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'admin':
        if (!userIsAdmin) {
          return (
            <div className="flex h-[calc(100vh-64px)] items-center justify-center bg-[var(--background)]">
              <div className="text-center p-8 bg-white rounded-lg border border-[var(--border-color)] shadow-sm">
                <h2 className="text-xl font-semibold text-[var(--text-primary)] mb-2">Access Denied</h2>
                <p className="text-[var(--text-secondary)] mb-4">Admin privileges are required to view this panel.</p>
                <button className="btn-primary" onClick={() => setCurrentView('map')}>Return to Map</button>
              </div>
            </div>
          );
        }
        return (
          <AdminPanel
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'emergency':
        return (
          <EmergencyResponse
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'nutrition':
        return (
          <NutritionTracker
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'partners':
        return (
          <CommunityPartners
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'food-rescue':
        return (
          <FoodRescueNetwork
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'meal-planning':
        return (
          <MealPlanning
            user={user}
            onClose={() => setCurrentView('map')}
          />
        );
      case 'schedule':
        return (
          <ScheduleManager
            schedules={schedules}
            activeTasks={activeTasks}
            listings={listings}
            onSchedulePickup={handleSchedulePickup}
            onScheduleDelivery={handleScheduleDelivery}
            onCreateTask={handleCreateTask}
            onViewChange={setCurrentView}
          />
        );
      case 'driver':
        return (
          <DriverInterface
            tasks={activeTasks}
            schedules={schedules}
            onTaskUpdate={(taskId, status) => {
              setActiveTasks(prev => prev.map(task =>
                task.id === taskId ? { ...task, status } : task
              ));
            }}
            onViewChange={setCurrentView}
          />
        );
      default:
        return (
          <div className="flex h-[calc(100vh-64px)] min-h-[500px]">
            {/* Desktop Sidebar */}
            <div className="sidebar w-96 bg-white border-r border-[var(--border-color)] flex flex-col hidden lg:flex overflow-hidden">
              <FilterPanel
                filters={filters}
                onFiltersChange={setFilters}
              />

              <div className="flex-1 overflow-y-auto p-4 space-y-4">
                <div className="flex justify-between items-center">
                  <h2 className="text-lg font-semibold text-[var(--text-primary)]">
                    {user && String(user.role).toLowerCase() === 'donor' ? 'My Listings' : 'All Listings'} ({(() => {
                      const isDonor = user && String(user.role).toLowerCase() === 'donor';
                      const getUid = () => {
                        try {
                          if (user && user.id != null) return String(user.id);
                          const cu = JSON.parse(localStorage.getItem('current_user') || 'null');
                          return cu && (cu.id != null || cu.user_id != null || cu.sub != null) ? String(cu.id ?? cu.user_id ?? cu.sub) : null;
                        } catch (_) { return null; }
                      };
                      const uid = getUid();
                      const ownOnly = isDonor ? (filteredListings || []).filter(l => {
                        try {
                          const did = (l && ((l.donor_id ?? l.donorId ?? l.owner_id ?? l.ownerId) ?? (l.donor && l.donor.id)))
                          return uid && did != null && String(did) === uid;
                        } catch (_) { return false; }
                      }) : filteredListings;
                      return (ownOnly || []).length;
                    })()})
                  </h2>
                </div>

                {(() => {
                  const isDonor = user && String(user.role).toLowerCase() === 'donor';
                  const getUid = () => {
                    try {
                      if (user && user.id != null) return String(user.id);
                      const cu = JSON.parse(localStorage.getItem('current_user') || 'null');
                      return cu && (cu.id != null || cu.user_id != null || cu.sub != null) ? String(cu.id ?? cu.user_id ?? cu.sub) : null;
                    } catch (_) { return null; }
                  };
                  const uid = getUid();
                  const sidebarListings = isDonor ? (filteredListings || []).filter(l => {
                    try {
                      const did = (l && ((l.donor_id ?? l.donorId ?? l.owner_id ?? l.ownerId) ?? (l.donor && l.donor.id)))
                      return uid && did != null && String(did) === uid;
                    } catch (_) { return false; }
                  }) : filteredListings;
                  return (sidebarListings || []).map(listing =>
                    <ListingCard
                      key={listing.id}
                      listing={listing}
                      onClaim={handleClaimListing}
                      onSelect={handleShowDetails}
                      user={user}
                    />
                  );
                })()}

                {(() => {
                  const isDonor = user && String(user.role).toLowerCase() === 'donor';
                  const getUid = () => {
                    try {
                      if (user && user.id != null) return String(user.id);
                      const cu = JSON.parse(localStorage.getItem('current_user') || 'null');
                      return cu && (cu.id != null || cu.user_id != null || cu.sub != null) ? String(cu.id ?? cu.user_id ?? cu.sub) : null;
                    } catch (_) { return null; }
                  };
                  const uid = getUid();
                  const sidebarListings = isDonor ? (filteredListings || []).filter(l => {
                    try {
                      const did = (l && ((l.donor_id ?? l.donorId ?? l.owner_id ?? l.ownerId) ?? (l.donor && l.donor.id)))
                      return uid && did != null && String(did) === uid;
                    } catch (_) { return false; }
                  }) : filteredListings;
                  return (sidebarListings || []).length === 0;
                })() && (
                    <div className="text-center py-8 text-[var(--text-secondary)]">
                      <div className="icon-search text-3xl mb-2"></div>
                      <p>No listings found{user && String(user.role).toLowerCase() === 'donor' ? ' for your account ' : ''}</p>
                    </div>
                  )}
              </div>
            </div>

            {/* Map - Full width on mobile, shared on desktop */}
            <div className="map-full-width flex-1 min-w-0 relative">
              {typeof MapSwitcher !== 'undefined' && (
                <MapSwitcher
                  maps={availableMaps}
                  activeMap={activeMap}
                  onChange={handleMapChange}
                />
              )}

              {/* View Toggle */}
              <div className="absolute top-4 right-4 z-10 bg-white rounded-lg shadow-md border border-gray-200 p-1 flex">
                <button
                  onClick={() => setViewMode('map')}
                  className={`px-3 py-2 rounded text-sm font-medium transition-colors flex items-center ${viewMode === 'map'
                    ? 'bg-[var(--primary-color)] text-white'
                    : 'text-gray-600 hover:text-[var(--primary-color)]'
                    }`}
                >
                  <div className="icon-map text-lg mr-1"></div>
                  Map
                </button>
                <button
                  onClick={() => setViewMode('list')}
                  className={`px-3 py-2 rounded text-sm font-medium transition-colors flex items-center ${viewMode === 'list'
                    ? 'bg-[var(--primary-color)] text-white'
                    : 'text-gray-600 hover:text-[var(--primary-color)]'
                    }`}
                >
                  <div className="icon-list text-lg mr-1"></div>
                  List
                </button>
              </div>

              {viewMode === 'map' ? (
                <MapComponent
                  listings={filteredListings}
                  selectedListing={selectedListing}
                  onListingSelect={setSelectedListing}
                  user={user}
                />
              ) : (
                <LocationListView
                  listings={getLocationsWithDistance()}
                  onListingClick={handleShowDetails}
                  userLocation={userLocation}
                />
              )}
            </div>
          </div>
        );
    }
  };

  try {
    return (
      <div className="min-h-screen bg-[var(--background)]" data-name="app" data-file="js/app.js">
        <Header
          user={user}
          onAuthClick={() => setShowAuthModal(true)}
          onLogout={() => {
            // clear persisted auth
            localStorage.removeItem('auth_token');
            localStorage.removeItem('current_user');
            setUser(null);
            dispatchFoodmapsAuthChanged();
          }}
          currentView={currentView}
          onViewChange={setCurrentView}
          currentZip={areaSearch?.zip || zipInput || '94103'}
          onZipClick={() => {
            setZipError('');
            setZipInput(areaSearch?.zip || zipInput || '94103');
            setShowZipPopup(true);
          }}
        />

        {typeof ZipLookupPopup !== 'undefined' && (
          <ZipLookupPopup
            isOpen={showZipPopup}
            onClose={() => setShowZipPopup(false)}
            zipInput={zipInput}
            onZipInputChange={(v) => { setZipInput(v); setZipError(''); }}
            searching={zipSearching}
            error={zipError}
            onApplyZip={handleApplyZip}
          />
        )}

        {renderView()}

        {showAuthModal && (
          <AuthModal
            onClose={() => setShowAuthModal(false)}
            onAuth={setUser}
          />
        )}

        {showForgotPasswordModal && (
          <ForgotPasswordModal
            onClose={() => setShowForgotPasswordModal(false)}
            onBackToLogin={() => {
              setShowForgotPasswordModal(false);
              setShowAuthModal(true);
            }}
          />
        )}


        {showDetailModal && selectedListing && (
          <ListingDetailModal
            listing={selectedListing}
            onClose={() => {
              setShowDetailModal(false);
              setSelectedListing(null);
            }}
            onClaim={handleClaimListing}
            user={user}
          />
        )}

        {showUserPortal && (
          <UserPortal
            user={user}
            onClose={() => setShowUserPortal(false)}
            onViewChange={setCurrentView}
            onUserUpdate={setUser}
          />
        )}

        {showOnboarding && (
          <OnboardingWizard
            user={user}
            onComplete={(updatedUser) => {
              setUser(updatedUser);
              setShowOnboarding(false);
            }}
            onSkip={() => setShowOnboarding(false)}
          />
        )}

        {showDetailedModal && detailedListing && (
          <DetailedModal
            listing={detailedListing}
            onClose={handleCloseDetailedModal}
            onClaim={handleClaimFromModal}
          />
        )}

        {showStoreMenu && (
          <StoreMenu
            storeId={selectedStoreId}
            onClose={() => {
              setShowStoreMenu(false);
              setSelectedStoreId(null);
            }}
          />
        )}

        {showStorePortal && (
          <StorePortal
            user={user}
            onClose={() => setShowStorePortal(false)}
          />
        )}

        {/* Phone Modal */}
        {typeof PhoneModal !== 'undefined' && (
          <PhoneModal
            isOpen={phoneModalOpen}
            onClose={handlePhoneClose}
            onSubmit={handlePhoneSubmit}
            initialPhone={phoneInitialRef.current}
          />
        )}

        {/* Alert Modal */}
        {typeof AlertModal !== 'undefined' && (
          <AlertModal
            isOpen={alertOpen}
            title={alertData.title}
            message={alertData.message}
            variant={alertData.variant}
            onClose={handleAlertClose}
          />
        )}

        {/* Confirmation Modal */}
        {typeof ConfirmationModal !== 'undefined' && (
          <ConfirmationModal
            isOpen={showConfirmationModal}
            listingId={pendingClaimId}
            onClose={() => {
              setShowConfirmationModal(false);
              setPendingClaimId(null);
            }}
            onConfirmed={async () => {
              // Refresh listings in-app to avoid full-page reload.
              try {
                await initializeApp();
              } catch (e) {
                console.warn('Failed to refresh listings after confirmation:', e);
              }
            }}
          />
        )}

        {/* Claim Confirmation Modal */}
        {typeof ClaimConfirmationModal !== 'undefined' && (
          <ClaimConfirmationModal
            isOpen={showClaimConfirmationModal}
            listing={pendingClaimListing}
            onClose={() => {
              setShowClaimConfirmationModal(false);
              setPendingClaimListing(null);
            }}
            onConfirm={async () => {
              setShowClaimConfirmationModal(false);
              setPendingClaimListing(null);
              // Refresh listings in-app to avoid full-page reload.
              try {
                await initializeApp();
              } catch (e) {
                console.warn('Failed to refresh listings after claim confirmation:', e);
              }
            }}
          />
        )}

        {/* User Profile Modal */}
        {showUserProfile && (
          <UserProfile
            user={user}
            initialTab={userProfileInitialTab}
            onClose={() => {
              setShowUserProfile(false);
              setUserProfileInitialTab('account');
            }}
            onUserUpdate={setUser}
          />
        )}

        {/* Distribution Center Map */}
        {showDistributionMap && (
          <div className="fixed inset-0 z-50 bg-white">
            <div className="h-full flex flex-col">
              <div className="bg-white border-b px-4 py-3 flex justify-between items-center">
                <h1 className="text-xl font-bold text-gray-900">Distribution Centers</h1>
                <button
                  onClick={() => {
                    setShowDistributionMap(false);
                    setPendingSharedCenterId(null);
                    // Drop ?center= from the URL after closing so a refresh
                    // doesn't reopen the shared center unexpectedly.
                    try {
                      const params = new URLSearchParams(window.location.search || '');
                      if (params.has('center')) {
                        params.delete('center');
                        const nextQuery = params.toString();
                        const nextUrl = `${window.location.pathname}${nextQuery ? `?${nextQuery}` : ''}${window.location.hash || ''}`;
                        window.history.replaceState(null, null, nextUrl);
                      }
                    } catch (_) { /* ignore */ }
                  }}
                  className="px-4 py-2 bg-gray-200 hover:bg-gray-300 rounded-lg transition-colors"
                >
                  Close
                </button>
              </div>
              <div className="flex-1">
                <DistributionCenterMap
                  user={user}
                  initialCenterId={pendingSharedCenterId}
                  onInitialCenterOpened={() => {
                    // Keep pending id so remounts still work until Close.
                  }}
                />
              </div>
            </div>
          </div>
        )}

        {/* Store Owner Dashboard */}
        {showStoreOwnerDashboard && user && String(user.role || '').toLowerCase() === 'store_owner' && (
          <StoreOwnerDashboard
            user={user}
            onClose={() => setShowStoreOwnerDashboard(false)}
          />
        )}

        {/* Message Support */}
        {showMessageSupport && (
          <MessageSupport
            user={user}
            onClose={() => setShowMessageSupport(false)}
          />
        )}

        {/* Donation Scheduler */}
        {showDonationScheduler && (
          <DonationScheduler
            user={user}
            onClose={() => setShowDonationScheduler(false)}
          />
        )}

        {/* Feedback Modal */}
        {showFeedbackModal && (
          <FeedbackModal
            onClose={() => setShowFeedbackModal(false)}
          />
        )}

        {/* Donor Impact Dashboard */}
        {showDonorImpact && user && user.role === 'donor' && (
          <DonorImpactDashboard
            user={user}
            onClose={() => setShowDonorImpact(false)}
          />
        )}

        {/* Dietary Preferences Modal */}
        {showDietaryPreferences && user && user.role === 'recipient' && (
          <DietaryPreferences
            user={user}
            onClose={() => setShowDietaryPreferences(false)}
            onUpdate={handleUserUpdate}
          />
        )}

        {/* Favorites Panel */}
        {showFavoritesPanel && user && (
          <FavoritesPanel onClose={() => setShowFavoritesPanel(false)} />
        )}

        {/* Pickup photo-check modal intentionally disabled. */}

        {/* Tutorial Mode */}
        {showTutorial && typeof TutorialMode !== 'undefined' && (
          <TutorialMode
            user={user}
            onClose={() => setShowTutorial(false)}
            onComplete={() => setShowTutorial(false)}
          />
        )}

        {/* Tutorial Launcher for new users */}
        {user && !showTutorial && typeof TutorialLauncher !== 'undefined' && (
          <TutorialLauncher
            user={user}
            onLaunch={() => setShowTutorial(true)}
          />
        )}

        {/* Safety and Trust Center */}
        {showSafetyCenter && user && (
          <SafetyCenter
            user={user}
            onClose={() => setShowSafetyCenter(false)}
          />
        )}

        {/* Pickup Reminders */}
        {showPickupReminders && user && window.PickupReminders && (
          <window.PickupReminders
            user={user}
            listings={listings}
            onClose={() => setShowPickupReminders(false)}
          />
        )}

        {/* Smart Notifications */}
        {showSmartNotifications && user && window.SmartNotifications && (
          <window.SmartNotifications
            user={user}
            onClose={() => setShowSmartNotifications(false)}
          />
        )}

        {/* Smart Storage Coach */}
        {showStorageCoach && window.SmartStorageCoach && (
          <window.SmartStorageCoach
            listing={storageCoachListing}
            onClose={() => {
              setShowStorageCoach(false);
              setStorageCoachListing(null);
            }}
          />
        )}

        {/* AI Recipe Suggestions (Nouri) */}
        {showMealSuggestions && user && (
          <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50 p-4">
            <div className="bg-white rounded-lg shadow-xl max-w-2xl w-full max-h-[90vh] overflow-y-auto relative">
              <button
                type="button"
                onClick={() => setShowMealSuggestions(false)}
                className="absolute top-3 right-3 text-gray-500 hover:text-gray-700 text-2xl leading-none z-10"
                aria-label="Close meal suggestions"
              >
                &times;
              </button>
              <div id="nouri-recipe-root" className="p-4" />
            </div>
          </div>
        )}

        {/* Spoilage Risk Alerts */}
        {showSpoilageAlerts && user && window.SpoilageRiskAlerts && (
          <window.SpoilageRiskAlerts
            user={user}
            claimedListings={listings.filter(l => {
              const status = String(l.status || '').toLowerCase();
              if (!['claimed', 'pending_confirmation', 'confirmed'].includes(status)) return false;
              const recipientId = l.recipient_id ?? l.recipientId ?? l.recipient?.id;
              return recipientId != null && String(recipientId) === String(user.id);
            })}
            onClose={() => setShowSpoilageAlerts(false)}
          />
        )}

        {/* SMS Consent Manager */}
        {showSMSConsent && user && window.SMSConsentManager && (
          <window.SMSConsentManager
            user={user}
            onClose={() => setShowSMSConsent(false)}
            onUpdate={handleUserUpdate}
          />
        )}
      </div>
    );
  } catch (error) {
    console.error('App component error:', error);
    return null;
  }
}

const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(
  <ErrorBoundary>
    <App />
  </ErrorBoundary>
);

// Render PhoneModal portal at body end via React 18 root if needed from global
// Integrate into App by appending JSX for PhoneModal
