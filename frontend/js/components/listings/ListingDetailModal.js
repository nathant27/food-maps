function getEffectiveStatusFromListing(listing) {
  try {
    if (typeof window !== 'undefined' && typeof window.getEffectiveListingStatus === 'function') {
      return String(window.getEffectiveListingStatus(listing) || '').toLowerCase();
    }
  } catch (_) {
    // Fall through to local calculation.
  }

  const rawStatus = String(listing?.status || '').toLowerCase();
  if (rawStatus && rawStatus !== 'available') return rawStatus;

  const toTimestamp = (field) => {
    const value = listing?.[field];
    if (!value) return null;
    const parsed = typeof window.parseListingTime === 'function'
      ? window.parseListingTime(value, field)
      : new Date(value);
    const ts = parsed ? parsed.getTime() : NaN;
    return Number.isFinite(ts) ? ts : null;
  };

  const deadlines = [
    toTimestamp('pickup_window_end'),
    toTimestamp('expiration_date')
  ].filter((value) => value != null);

  if (deadlines.length && Math.min(...deadlines) <= Date.now()) return 'expired';
  return rawStatus || 'available';
}

function listingInstant(value, field) {
  if (typeof window.parseListingTime === 'function') {
    return window.parseListingTime(value, field);
  }
  const date = value ? new Date(value) : null;
  return date && Number.isFinite(date.getTime()) ? date : null;
}

function toDateTimeLocalValue(value, field) {
  if (!value) return '';
  const date = listingInstant(value, field);
  if (!date || Number.isNaN(date.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function getRelistDefaults() {
  const now = new Date();
  const start = new Date(now.getTime() + 30 * 60 * 1000);
  const end = new Date(start.getTime() + 24 * 60 * 60 * 1000);
  return {
    pickupStart: toDateTimeLocalValue(start.toISOString()),
    pickupEnd: toDateTimeLocalValue(end.toISOString())
  };
}

const FAVORITES_UPDATED_EVENT = 'foodmaps:favorites-updated';

function dispatchFavoritesUpdated(detail = {}) {
  try {
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
      window.dispatchEvent(new CustomEvent(FAVORITES_UPDATED_EVENT, { detail }));
    }
  } catch (_) {
    // Ignore broadcast failures.
  }
}

function ListingDetailModal({ listing, onClose, onClaim, user }) {
  if (!listing) return null;

  const [isEditing, setIsEditing] = React.useState(false);
  const [showDeleteConfirm, setShowDeleteConfirm] = React.useState(false);
  const [isDeleting, setIsDeleting] = React.useState(false);
  const [contact, setContact] = React.useState(null);
  const [contactError, setContactError] = React.useState(null);
  const [contactLoading, setContactLoading] = React.useState(false);
  const [isFavorite, setIsFavorite] = React.useState(false);
  const [favoriteId, setFavoriteId] = React.useState(null);
  const [savingFavorite, setSavingFavorite] = React.useState(false);
  const relistDefaults = getRelistDefaults();
  const [editData, setEditData] = React.useState({
    title: listing.title || '',
    description: listing.description || '',
    qty: listing.qty || '',
    unit: listing.unit || '',
    address: listing.address || '',
    pickupStart: toDateTimeLocalValue(listing.pickup_window_start) || relistDefaults.pickupStart,
    pickupEnd: (listing.pickup_window_end
      ? toDateTimeLocalValue(listing.pickup_window_end)
      : toDateTimeLocalValue(listing.expiration_date, 'expiration_date')) || relistDefaults.pickupEnd
  });

  const listingStatus = getEffectiveStatusFromListing(listing);
  const canClaim = user && String(user.role).toLowerCase() === 'recipient' && listingStatus === 'available';
  const normalizeRole = React.useCallback((value) => {
    if (value == null) return '';
    const raw = String(value).trim().toLowerCase();
    if (!raw) return '';
    if (raw.includes('donor')) return 'donor';
    if (raw.includes('recipient')) return 'recipient';
    if (raw.includes('volunteer')) return 'volunteer';
    if (raw.includes('driver')) return 'driver';
    if (raw.includes('dispatcher')) return 'dispatcher';
    if (raw.includes('admin')) return 'admin';
    return raw;
  }, []);
  // Only the listing owner can edit; detect owner robustly
  let currentUserId = null;
  // Prefer prop.user.id if present
  if (user && user.id != null) currentUserId = String(user.id);
  if (!currentUserId && user && user.user_id != null) currentUserId = String(user.user_id);
  if (!currentUserId && user && user.sub != null) currentUserId = String(user.sub);
  if (!currentUserId) {
    try {
      const cu = JSON.parse(localStorage.getItem('current_user'));
      currentUserId = cu && (cu.id || cu.user_id || cu.sub) ? String(cu.id || cu.user_id || cu.sub) : null;
    } catch (e) { /* ignore */ }
  }
  // Support multiple donor/owner id shapes
  const rawDonorId = (listing && (
    (listing.donor_id != null ? listing.donor_id : null) ??
    (listing.donorId != null ? listing.donorId : null) ??
    (listing.owner_id != null ? listing.owner_id : null) ??
    (listing.ownerId != null ? listing.ownerId : null) ??
    (listing.donor && listing.donor.id != null ? listing.donor.id : null)
  ));
  const listingId = listing && listing.id != null ? String(listing.id) : null;
  const listingDonorId = rawDonorId != null ? String(rawDonorId) : null;
  const userRole = React.useMemo(() => {
    const fromUser = normalizeRole(
      user?.role ?? user?.user_role ?? user?.userType ?? user?.user_type ?? user?.account_type ?? user?.location_type
    );
    if (fromUser) return fromUser;
    try {
      const stored = JSON.parse(localStorage.getItem('current_user') || 'null');
      return normalizeRole(
        stored?.role ?? stored?.user_role ?? stored?.userType ?? stored?.user_type ?? stored?.account_type ?? stored?.location_type
      );
    } catch (_) {
      // Fall through to token role parsing.
    }

    try {
      const token = localStorage.getItem('auth_token');
      if (token) {
        const parts = token.split('.');
        if (parts.length >= 2) {
          let payload = parts[1].replace(/-/g, '+').replace(/_/g, '/');
          const pad = payload.length % 4;
          if (pad) payload += '='.repeat(4 - pad);
          const decoded = JSON.parse(atob(payload));
          return normalizeRole(decoded?.role ?? decoded?.user_role ?? decoded?.userType ?? decoded?.user_type ?? decoded?.location_type);
        }
      }
    } catch (_) { }

    return '';
  }, [user, normalizeRole]);
  const canEdit = userRole === 'donor' && currentUserId && listingDonorId && (currentUserId === listingDonorId);
  const isOwnListing = Boolean(currentUserId && listingDonorId && currentUserId === listingDonorId);
  const canFavoriteListing = userRole !== 'donor';

  const getListingFavoritesMap = React.useCallback(() => {
    if (!currentUserId) return {};
    try {
      const raw = JSON.parse(localStorage.getItem(`favorite_listing_ids:${currentUserId}`) || '{}');
      if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
      return raw;
    } catch (_) {
      return {};
    }
  }, [currentUserId]);

  const setListingFavoritesMap = React.useCallback((map) => {
    if (!currentUserId) return;
    try {
      localStorage.setItem(`favorite_listing_ids:${currentUserId}`, JSON.stringify(map || {}));
    } catch (_) {
      // Ignore persistence failures.
    }
  }, [currentUserId]);

  const findListingFavorite = React.useCallback((favorites) => {
    if (!Array.isArray(favorites) || !listingDonorId) return null;

    return favorites.find((fav) => {
      if (String(fav?.location_type || '').toLowerCase() !== 'donor') return false;

      const favoriteDonorId = fav?.donor?.id ?? fav?.donor_id;
      if (favoriteDonorId != null) {
        return String(favoriteDonorId) === String(listingDonorId);
      }

      if (fav?.location_id != null) {
        return String(fav.location_id) === String(listingDonorId) || String(fav.location_id) === String(listing.id);
      }

      return false;
    }) || null;
  }, [listingDonorId, listingId]);

  const refreshFavoriteState = React.useCallback(async () => {
    if (!user || !canFavoriteListing || !currentUserId || !listingDonorId || !listingId) {
      setIsFavorite(false);
      setFavoriteId(null);
      return;
    }

    try {
      const favoriteMap = getListingFavoritesMap();
      const donorListingIds = Array.isArray(favoriteMap[listingDonorId])
        ? favoriteMap[listingDonorId].map((id) => String(id))
        : [];
      setIsFavorite(donorListingIds.includes(listingId));
      setFavoriteId(null);
    } catch (err) {
      console.error('Error checking favorite status in detail modal:', err);
      setIsFavorite(false);
      setFavoriteId(null);
    }
  }, [user, canFavoriteListing, currentUserId, listingDonorId, listingId, getListingFavoritesMap]);

  // Determine if this listing is claimed by me (recipient) using backend field or local fallback
  const isClaimedByMe = React.useMemo(() => {
    if (!currentUserId) return false;
    const status = listingStatus;
    if (status !== 'claimed') return false;
    const rid = listing.recipient_id ?? listing.recipientId ?? null;
    if (rid != null && String(rid) === String(currentUserId)) return true;
    // Fallback to localStorage cache set at claim time
    try {
      const key = `my_claimed_ids:${currentUserId}`;
      const raw = localStorage.getItem(key);
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) && arr.some(id => String(id) === String(listing.id));
    } catch (_) { return false; }
  }, [listing, currentUserId, listingStatus]);

  // Fetch counterparty contact if eligible
  React.useEffect(() => {
    let cancelled = false;
    async function fetchContact() {
      try {
        setContactError(null);
        setContact(null);
        setContactLoading(true);
        const token = localStorage.getItem('auth_token');
        if (!token) {
          throw new Error('Not signed in');
        }

        let data = null;
        if (window.listingAPI && typeof window.listingAPI.getCounterparty === 'function') {
          data = await window.listingAPI.getCounterparty(listing.id, { timeout: 10000 });
        } else {
          // Fallback path if API helpers failed to load.
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), 10000);
          try {
            const response = await fetch(`/api/listings/user-details/${listing.id}`, {
              headers: {
                'Authorization': `Bearer ${token}`,
                'Content-Type': 'application/json'
              },
              signal: controller.signal
            });

            if (!response.ok) {
              const errorData = await response.json().catch(() => ({}));
              throw new Error(errorData.detail || `API Error: ${response.status}`);
            }

            data = await response.json();
          } catch (error) {
            if (error && error.name === 'AbortError') {
              throw new Error('Request timeout');
            }
            throw error;
          } finally {
            clearTimeout(timer);
          }
        }

        if (!cancelled) setContact(data || null);
      } catch (e) {
        if (!cancelled) setContactError(e?.message || 'Failed to fetch contact');
      } finally {
        if (!cancelled) setContactLoading(false);
      }
    }

    const status = listingStatus;
    const shouldFetch = (
      status === 'claimed' && (
        (userRole === 'recipient' && isClaimedByMe) ||
        (userRole === 'donor' && canEdit)
      )
    );
    if (shouldFetch) {
      fetchContact();
    } else {
      setContact(null);
      setContactError(null);
      setContactLoading(false);
    }
    return () => { cancelled = true; };
  }, [listing.id, listingStatus, userRole, isClaimedByMe, canEdit]);

  // Check if this listing is favorited
  React.useEffect(() => {
    refreshFavoriteState();
  }, [refreshFavoriteState]);

  React.useEffect(() => {
    const onFavoritesUpdated = (event) => {
      const changedListingId = event?.detail?.listingId != null ? String(event.detail.listingId) : null;
      if (!changedListingId || !listingId || changedListingId === listingId) {
        refreshFavoriteState();
      }
    };

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener(FAVORITES_UPDATED_EVENT, onFavoritesUpdated);
    }

    return () => {
      if (typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
        window.removeEventListener(FAVORITES_UPDATED_EVENT, onFavoritesUpdated);
      }
    };
  }, [listingId, refreshFavoriteState]);

  const toggleFavorite = async () => {
    if (!user) {
      if (typeof window.showAlert === 'function') window.showAlert('Please sign in to save favorites', { variant: 'error' });
      return;
    }
    if (!canFavoriteListing) {
      if (typeof window.showAlert === 'function') window.showAlert('Donor accounts cannot save favorites.', { variant: 'error' });
      return;
    }
    if (savingFavorite) return;
    if (!listingDonorId || !listingId || !currentUserId) {
      if (typeof window.showAlert === 'function') window.showAlert('Unable to save this listing right now. Please refresh and try again.', { variant: 'error' });
      return;
    }

    setSavingFavorite(true);
    try {
      const previousMap = getListingFavoritesMap();
      const previousDonorListingIds = Array.isArray(previousMap[listingDonorId])
        ? previousMap[listingDonorId].map((id) => String(id))
        : [];
      const donorListingSet = new Set(previousDonorListingIds);
      const wasFavorite = donorListingSet.has(listingId);

      if (wasFavorite) {
        donorListingSet.delete(listingId);
      } else {
        donorListingSet.add(listingId);
      }

      const nextMap = { ...previousMap };
      if (donorListingSet.size > 0) {
        nextMap[listingDonorId] = Array.from(donorListingSet);
      } else {
        delete nextMap[listingDonorId];
      }

      setListingFavoritesMap(nextMap);
      setIsFavorite(!wasFavorite);
      dispatchFavoritesUpdated({ donorId: listingDonorId, listingId });

      if (isFavorite) {
        if (donorListingSet.size === 0 && window.favoritesAPI && typeof window.favoritesAPI.getAll === 'function') {
          const favorites = await window.favoritesAPI.getAll();
          const removeId = findListingFavorite(favorites)?.id || null;
          if (removeId && typeof window.favoritesAPI.remove === 'function') {
            await window.favoritesAPI.remove(removeId);
          }
        }
        setFavoriteId(null);
      } else {
        if (!window.favoritesAPI || typeof window.favoritesAPI.addFromListing !== 'function') {
          throw new Error('Favorites service not available');
        }

        await window.favoritesAPI.addFromListing({
          ...listing,
          donor_id: listingDonorId
        });
        setFavoriteId(null);
      }
    } catch (error) {
      console.error('Error toggling favorite in detail modal:', error);
      const rollbackMap = getListingFavoritesMap();
      const rollbackSet = new Set(Array.isArray(rollbackMap[listingDonorId]) ? rollbackMap[listingDonorId].map((id) => String(id)) : []);
      if (isFavorite) {
        rollbackSet.add(listingId);
      } else {
        rollbackSet.delete(listingId);
      }
      if (rollbackSet.size > 0) {
        rollbackMap[listingDonorId] = Array.from(rollbackSet);
      } else {
        delete rollbackMap[listingDonorId];
      }
      setListingFavoritesMap(rollbackMap);
      setIsFavorite(isFavorite);
      dispatchFavoritesUpdated({ donorId: listingDonorId, listingId });
      if (typeof window.showAlert === 'function') {
        window.showAlert(error?.message || 'Failed to update favorites', { variant: 'error' });
      }
    } finally {
      setSavingFavorite(false);
    }
  };

  const getStatusColor = (status) => {
    const normalized = (status || '').toString().toLowerCase();
    if (['available', 'claimed', 'pending_confirmation', 'expired', 'completed'].includes(normalized)) {
      return `status-${normalized}`;
    }
    return 'bg-gray-100 text-gray-800';
  };

  const getDisplayStatus = (status) => {
    const statusLower = (status || '').toString().toLowerCase();
    if (!statusLower) return 'Unknown';
    if (statusLower === 'pending_confirmation') return 'Pending Confirmation';
    return statusLower
      .split('_')
      .map(part => part.charAt(0).toUpperCase() + part.slice(1))
      .join(' ');
  };

  const saveEdits = async () => {
    try {
      if (!canEdit) { 
        if (typeof window.showAlert === 'function') 
          window.showAlert('You are not authorized to edit this listing.', { title: 'Not allowed', variant: 'error' }); 
        return; 
      }

      const startTs = editData.pickupStart ? new Date(editData.pickupStart).getTime() : null;
      const endTs = editData.pickupEnd ? new Date(editData.pickupEnd).getTime() : null;
      if (startTs != null && endTs != null) {
        if (!Number.isFinite(startTs) || !Number.isFinite(endTs)) {
          if (typeof window.showAlert === 'function') {
            window.showAlert('Please enter valid pickup dates.', { title: 'Invalid dates', variant: 'error' });
          }
          return;
        }
        if (endTs <= startTs) {
          if (typeof window.showAlert === 'function') {
            window.showAlert('Pickup end must be after pickup start.', { title: 'Invalid dates', variant: 'error' });
          }
          return;
        }
      }

      const relistingFromExpired = listingStatus === 'expired' && Number.isFinite(endTs) && endTs > Date.now();
      const payload = {
        title: editData.title,
        desc: editData.description,
        qty: editData.qty,
        unit: editData.unit,
        address: editData.address,
        pickup_start: editData.pickupStart ? new Date(editData.pickupStart).toISOString() : null,
        pickup_end: editData.pickupEnd ? new Date(editData.pickupEnd).toISOString() : null,
        expiration_date: editData.pickupEnd ? new Date(editData.pickupEnd).toISOString() : null
      };

      if (relistingFromExpired) {
        payload.status = 'available';
        payload.recipient_id = null;
      }
      
      if (window.databaseService && window.databaseService.updateListing) {
        const resp = await window.databaseService.updateListing(listing.id, payload);
        
        if (!resp || !resp.success) {
          if (typeof window.showAlert === 'function') 
            window.showAlert(resp?.error || 'Failed to save changes.', { title: 'Error', variant: 'error' });
          return;
        }
        
        if (typeof window.showAlert === 'function') 
          window.showAlert(relistingFromExpired ? 'Listing relisted successfully!' : 'Listing updated successfully!', { title: 'Success', variant: 'success' });
        
        setIsEditing(false);
        
        // Reload to show updated data
        setTimeout(() => window.location.reload(), 500);
      }
    } catch (e) {
      console.error('Failed to save listing edits', e);
      if (typeof window.showAlert === 'function') 
        window.showAlert('Failed to save changes.', { title: 'Error', variant: 'error' });
    }
  };

  const handleDelete = async () => {
    try {
      if (!canEdit) { if (typeof window.showAlert === 'function') window.showAlert('You are not authorized to delete this listing.', { title: 'Not allowed', variant: 'error' }); return; }
      // Require a real auth token (demo login will not work for protected endpoints)
      const token = localStorage.getItem('auth_token');
      if (!token) {
        setShowDeleteConfirm(false);
        if (typeof window.showAlert === 'function') window.showAlert('Please sign in to delete this listing. Use a donor account that owns the listing.', { title: 'Sign in required', variant: 'error' });
        try { if (window.openAuthModal) window.openAuthModal(); } catch (e) { }
        return;
      }
      setIsDeleting(true);
      let ok = false;
      let lastStatus = null;
      let lastError = null;
      // Prefer unified API helper if present
      if (window.listingAPI && typeof window.listingAPI.delete === 'function') {
        try {
          await window.listingAPI.delete(listing.id, { timeout: 10000 });
          ok = true;
        } catch (err) {
          console.error('listingAPI.delete failed, falling back:', err);
          lastError = err;
          try {
            // Extract status code if embedded in message
            const m = (err && err.message) ? err.message.match(/API Error:\s*(\d{3})/) : null;
            if (m && m[1]) lastStatus = parseInt(m[1], 10);
          } catch (_) { }
        }
      }
      // Fallback direct fetch to backend route
      if (!ok) {
        try {
          const headers = { Authorization: `Bearer ${token}` };
          const controller = new AbortController();
          const timer = setTimeout(() => controller.abort(), 10000);
          const resp = await fetch(`/api/listings/get/${listing.id}`, { method: 'DELETE', headers, signal: controller.signal });
          clearTimeout(timer);
          ok = resp && resp.ok;
          lastStatus = resp ? resp.status : lastStatus;
        } catch (err) {
          console.error('Direct DELETE failed:', err);
          lastError = err;
        }
      }
      if (!ok) {
        // Tailored auth/permission messaging
        if (lastStatus === 401) {
          setShowDeleteConfirm(false);
          if (typeof window.showAlert === 'function') window.showAlert('Your session is missing or expired. Please sign in to continue.', { title: 'Session expired', variant: 'error' });
          try { if (window.openAuthModal) window.openAuthModal(); } catch (e) { }
        } else if (lastStatus === 403) {
          if (typeof window.showAlert === 'function') window.showAlert('You can only delete listings you own.', { title: 'Not allowed', variant: 'error' });
        } else if (lastError && (lastError.name === 'AbortError' || /timeout/i.test(String(lastError.message)))) {
          if (typeof window.showAlert === 'function') window.showAlert('The server didn’t respond. Check your API URL and network, then try again.', { title: 'Timeout', variant: 'error' });
        } else {
          if (typeof window.showAlert === 'function') window.showAlert('Failed to delete listing.', { title: 'Error', variant: 'error' });
        }
        setIsDeleting(false);
        return;
      }

      // Remove from local snapshot to keep UI in sync
      try {
        if (window.databaseService && Array.isArray(window.databaseService.listings)) {
          window.databaseService.listings = window.databaseService.listings.filter(l => String(l.id) !== String(listing.id));
        }
      } catch (e) { /* ignore */ }

      // Notify the app so React state (and the map) refresh without a full reload.
      try {
        window.dispatchEvent(new CustomEvent('listingDeleted', { detail: { id: listing.id } }));
      } catch (e) { /* ignore */ }

      try { if (window.recenterMap) window.recenterMap(); } catch (e) { }
      setShowDeleteConfirm(false);
      setIsDeleting(false);
      if (typeof onClose === 'function') onClose();
    } catch (e) {
      console.error('Delete listing error', e);
      if (typeof window.showAlert === 'function') window.showAlert('Failed to delete listing.', { title: 'Error', variant: 'error' });
      setIsDeleting(false);
    }
  };


  return (
    <div className="fixed inset-0 bg-black bg-opacity-50 flex items-center justify-center z-50 p-4">
      <div className="bg-white rounded-lg max-w-2xl w-full max-h-[90vh] overflow-y-auto">
        <div className="sticky top-0 bg-white border-b border-gray-200 px-6 py-4 flex items-center justify-between">
          <h2 className="text-xl font-bold text-gray-900">Food Listing Details</h2>
          <div className="flex items-center gap-2">
            {user && canFavoriteListing && (
              <button 
                onClick={toggleFavorite}
                disabled={savingFavorite}
                className={`text-2xl px-3 py-2 rounded transition-all ${isFavorite ? 'hover:scale-110' : 'hover:scale-110 opacity-60'}`}
                title={isFavorite ? 'Remove from favorites' : 'Add to favorites'}
              >
                <svg className={`w-6 h-6 ${isFavorite ? 'text-yellow-700' : 'text-gray-500'}`} viewBox="0 0 24 24" fill={isFavorite ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon>
                </svg>
              </button>
            )}
            {canEdit && (
              <button onClick={() => setIsEditing(prev => !prev)} className="text-sm px-3 py-2 bg-blue-50 border border-blue-100 rounded text-blue-700">
                {isEditing ? 'Cancel' : 'Edit'}
              </button>
            )}
            <button onClick={onClose} className="text-gray-500 hover:text-gray-700">Close</button>
          </div>
        </div>

        <div className="p-6 space-y-6">
          <div>
            <h3 className="text-2xl font-bold text-gray-900 mb-2">{listing.title}</h3>
            <span className={`inline-block px-3 py-1 rounded-full text-sm font-medium ${getStatusColor(listingStatus)}`}>
              {getDisplayStatus(listingStatus)}
            </span>
            {typeof PrivateListingTag !== 'undefined' && (
              <PrivateListingTag listing={listing} className="ml-2 align-middle" />
            )}
          </div>

          {isEditing && canEdit ? (
            <div className="space-y-3">
              <div>
                <label className="block text-sm text-gray-600">Title</label>
                <input value={editData.title} onChange={(e) => setEditData({ ...editData, title: e.target.value })} className="w-full p-2 border rounded" />
              </div>
              <div>
                <label className="block text-sm text-gray-600">Description</label>
                <textarea value={editData.description} onChange={(e) => setEditData({ ...editData, description: e.target.value })} className="w-full p-2 border rounded" />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-sm text-gray-600">Quantity</label>
                  <input value={editData.qty} onChange={(e) => setEditData({ ...editData, qty: e.target.value })} className="w-full p-2 border rounded" />
                </div>
                <div>
                  <label className="block text-sm text-gray-600">Unit</label>
                  <input value={editData.unit} onChange={(e) => setEditData({ ...editData, unit: e.target.value })} className="w-full p-2 border rounded" />
                </div>
              </div>
              <div>
                <label className="block text-sm text-gray-600">Address</label>
                <input value={editData.address} onChange={(e) => setEditData({ ...editData, address: e.target.value })} className="w-full p-2 border rounded" />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <div>
                  <label className="block text-sm text-gray-600">Pickup Start</label>
                  <input
                    type="datetime-local"
                    value={editData.pickupStart}
                    onChange={(e) => setEditData({ ...editData, pickupStart: e.target.value })}
                    className="w-full p-2 border rounded"
                  />
                </div>
                <div>
                  <label className="block text-sm text-gray-600">Pickup End</label>
                  <input
                    type="datetime-local"
                    value={editData.pickupEnd}
                    onChange={(e) => setEditData({ ...editData, pickupEnd: e.target.value })}
                    className="w-full p-2 border rounded"
                  />
                </div>
              </div>
              {listingStatus === 'expired' && (
                <div className="p-3 rounded border border-amber-200 bg-amber-50">
                  <div className="text-sm text-amber-900 font-medium mb-2">Relist this expired listing quickly</div>
                  <button
                    onClick={() => {
                      const defaults = getRelistDefaults();
                      setEditData(prev => ({ ...prev, pickupStart: defaults.pickupStart, pickupEnd: defaults.pickupEnd }));
                    }}
                    className="text-sm px-3 py-2 bg-amber-100 border border-amber-200 rounded text-amber-800"
                  >
                    Use next 24 hours
                  </button>
                </div>
              )}
              <div className="flex gap-2">
                <button onClick={saveEdits} className="btn-primary">Save</button>
                <button onClick={() => setIsEditing(false)} className="btn-secondary">Cancel</button>
                <button onClick={() => setShowDeleteConfirm(true)} className="btn-danger">Delete Listing</button>
              </div>
            </div>
          ) : (
            <div className="space-y-6">
              {listingStatus === 'expired' && canEdit && (
                <div className="p-4 rounded-lg border border-red-200 bg-red-50">
                  <div className="text-sm font-semibold text-red-900 mb-1">This listing has expired</div>
                  <div className="text-sm text-red-800 mb-3">Update the pickup window to relist it.</div>
                  <button
                    onClick={() => {
                      const defaults = getRelistDefaults();
                      setEditData(prev => ({ ...prev, pickupStart: defaults.pickupStart, pickupEnd: defaults.pickupEnd }));
                      setIsEditing(true);
                    }}
                    className="px-4 py-2 rounded bg-red-600 text-white text-sm font-medium hover:bg-red-700"
                  >
                    Relist Now
                  </button>
                </div>
              )}

              {/* Description Section */}
              {listing.description && (
                <div className="bg-gray-50 rounded-lg p-4">
                  <h4 className="text-sm font-semibold text-gray-900 mb-2">Description</h4>
                  <p className="text-sm text-gray-700">{listing.description}</p>
                </div>
              )}

              {/* Food Information */}
              <div>
                <h4 className="text-sm font-semibold text-gray-900 mb-3">Food Information</h4>
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <div className="text-xs text-gray-600 mb-1">Category</div>
                    <div className="text-sm font-medium text-gray-900 capitalize">{listing.category || '—'}</div>
                  </div>
                  <div>
                    <div className="text-xs text-gray-600 mb-1">Quantity</div>
                    <div className="text-sm font-medium text-gray-900">{listing.qty} {listing.unit}</div>
                  </div>
                  {listing.weight && (
                    <div>
                      <div className="text-xs text-gray-600 mb-1">Weight</div>
                      <div className="text-sm font-medium text-gray-900">{listing.weight} lbs</div>
                    </div>
                  )}
                  {listing.perishability && (
                    <div>
                      <div className="text-xs text-gray-600 mb-1">Perishability</div>
                      <div className="text-sm font-medium text-gray-900 capitalize">{listing.perishability}</div>
                    </div>
                  )}
                </div>
              </div>

              {/* Pickup Information */}
              <div>
                <h4 className="text-sm font-semibold text-gray-900 mb-3">Pickup Information</h4>
                <div className="space-y-3">
                  <div>
                    <div className="text-xs text-gray-600 mb-1">Pickup Address</div>
                    <div className="text-sm font-medium text-gray-900">{listing.address}</div>
                  </div>
                  {(listing.pickup_window_start || listing.pickup_window_end) && (
                    <div className="grid grid-cols-2 gap-4">
                      {listing.pickup_window_start && (
                        <div>
                          <div className="text-xs text-gray-600 mb-1">Window Start</div>
                          <div className="text-sm font-medium text-gray-900">
                            {(listingInstant(listing.pickup_window_start) || new Date(listing.pickup_window_start)).toLocaleString('en-US', {
                              month: 'short',
                              day: 'numeric',
                              hour: 'numeric',
                              minute: '2-digit'
                            })}
                          </div>
                        </div>
                      )}
                      {listing.pickup_window_end && (
                        <div>
                          <div className="text-xs text-gray-600 mb-1">Window End</div>
                          <div className="text-sm font-medium text-gray-900">
                            {(listingInstant(listing.pickup_window_end) || new Date(listing.pickup_window_end)).toLocaleString('en-US', {
                              month: 'short',
                              day: 'numeric',
                              hour: 'numeric',
                              minute: '2-digit'
                            })}
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                  {listing.expiration_date && (
                    <div>
                      <div className="text-xs text-gray-600 mb-1">Expires</div>
                      <div className="text-sm font-medium text-gray-900">
                        {new Date(listing.expiration_date).toLocaleDateString('en-US', {
                          weekday: 'short',
                          month: 'short',
                          day: 'numeric',
                          year: 'numeric',
                          hour: 'numeric',
                          minute: '2-digit'
                        })}
                      </div>
                    </div>
                  )}
                  {(listing.coords_lat && listing.coords_lng) && (
                    <div>
                      <button
                        onClick={() => window.open(`https://www.google.com/maps/dir/?api=1&destination=${listing.coords_lat},${listing.coords_lng}`, '_blank')}
                        className="text-sm text-blue-600 hover:text-blue-800 font-medium flex items-center gap-1"
                      >
                        <span></span> Get Directions
                      </button>
                    </div>
                  )}
                </div>
              </div>

              {/* Listing Information */}
              <div>
                <h4 className="text-sm font-semibold text-gray-900 mb-3">Listing Information</h4>
                <div className="grid grid-cols-2 gap-4">
                  <div>
                    <div className="text-xs text-gray-600 mb-1">Status</div>
                    <span className={`inline-block px-2 py-1 rounded-full text-xs font-medium ${getStatusColor(listingStatus)}`}>
                      {getDisplayStatus(listingStatus)}
                    </span>
                  </div>
                  {listing.created_at && (
                    <div>
                      <div className="text-xs text-gray-600 mb-1">Posted</div>
                      <div className="text-sm font-medium text-gray-900">
                        {new Date(listing.created_at).toLocaleDateString('en-US', {
                          month: 'short',
                          day: 'numeric',
                          year: 'numeric'
                        })}
                      </div>
                    </div>
                  )}
                </div>
              </div>

              {/* Contact info for counterpart when claimed and authorized */}
              {(listingStatus === 'claimed' || listingStatus === 'pending_confirmation') && (
                (userRole === 'recipient' && isClaimedByMe) || (userRole === 'donor' && canEdit)
              ) && (
                  <div className="mt-2 p-3 border border-blue-200 rounded bg-blue-50">
                    <div className="text-sm font-medium text-blue-900 mb-1">
                      {userRole === 'recipient' ? 'Donor Contact' : 'Recipient Contact'}
                    </div>
                    {contactLoading ? (
                      <div className="text-sm text-blue-800">Loading contact…</div>
                    ) : contactError ? (
                      <div className="text-sm text-red-700">{contactError}</div>
                    ) : contact ? (
                      <div className="text-sm text-blue-900">
                        <div><span className="font-semibold">Name:</span> {contact.name || '—'}</div>
                        <div><span className="font-semibold">Phone:</span> {contact.phone || '—'}</div>
                      </div>
                    ) : (
                      <div className="text-sm text-blue-800">Contact not available.</div>
                    )}
                  </div>
                )}

              <div className="flex space-x-3 pt-4">
                {canClaim && isOwnListing ? (
                  <div className="flex-1 bg-gray-100 text-gray-800 px-4 py-2 rounded-lg text-center">You posted this listing, so you can't claim it</div>
                ) : canClaim ? (
                  <button onClick={() => { onClaim(listing.id); onClose(); }} className="flex-1 bg-green-600 text-white px-4 py-2 rounded-lg">Claim This Food</button>
                ) : (listingStatus === 'claimed' || listingStatus === 'pending_confirmation') ? (
                  <div className="flex-1 bg-yellow-100 text-yellow-800 px-4 py-2 rounded-lg text-center">Already Claimed</div>
                ) : listingStatus === 'expired' ? (
                  <div className="flex-1 bg-red-100 text-red-800 px-4 py-2 rounded-lg text-center">Expired</div>
                ) : (
                  <div className="flex-1 bg-gray-100 text-gray-800 px-4 py-2 rounded-lg text-center">{userRole === 'donor' ? 'Only recipients can claim food' : 'Not Available'}</div>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
      {/* Delete confirmation modal */}
      {showDeleteConfirm && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center">
          <div className="absolute inset-0 bg-black/60" onClick={() => !isDeleting && setShowDeleteConfirm(false)}></div>
          <div className="relative bg-white rounded-lg shadow-xl w-full max-w-md mx-4 p-6">
            <div className="flex items-start gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-full bg-red-50">
                <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" strokeWidth={1.5} stroke="currentColor" className="h-6 w-6 text-red-600">
                  <path strokeLinecap="round" strokeLinejoin="round" d="M12 9v3m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
                </svg>
              </div>
              <div>
                <h3 className="text-lg font-semibold text-gray-900">Delete listing?</h3>
                <p className="mt-1 text-sm text-gray-600">This action cannot be undone. "{listing.title}" will be permanently removed.</p>
              </div>
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <button disabled={isDeleting} onClick={() => setShowDeleteConfirm(false)} className="btn-secondary">Cancel</button>
              <button disabled={isDeleting} onClick={handleDelete} className="btn-danger">
                {isDeleting ? 'Deleting…' : 'Delete'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// Expose globally for Babel in-browser usage
try { window.ListingDetailModal = ListingDetailModal; } catch (e) { }