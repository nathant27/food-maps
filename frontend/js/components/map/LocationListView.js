function LocationListView({ listings, onListingClick, onClaim, user, userLocation }) {
  const items = Array.isArray(listings) ? listings : [];
  const formatDistance = (d) => {
    if (typeof d !== 'number' || !isFinite(d) || d <= 0) return null;
    return d < 0.1 ? '< 0.1 mi' : `${d.toFixed(1)} mi`;
  };

  return (
    <div className="h-full overflow-y-auto bg-gray-50">
      {/* pt clears the floating Map/List toggle */}
      <div className="max-w-2xl mx-auto px-3 sm:px-4 pt-16 pb-24">
        <div className="flex items-baseline justify-between mb-3 px-1">
          <h3 className="font-semibold text-gray-900">Food Listings</h3>
          <span className="text-sm text-gray-500">
            {items.length} {items.length === 1 ? 'listing' : 'listings'}
            {userLocation ? ' · nearest first' : ''}
          </span>
        </div>

        {items.length === 0 ? (
          <div className="text-center py-16 px-6 bg-white rounded-xl border border-gray-200">
            <div className="text-3xl mb-2" aria-hidden="true">🍽️</div>
            <p className="font-medium text-gray-800">No listings nearby right now</p>
            <p className="text-sm text-gray-500 mt-1">Try another ZIP code or check back soon.</p>
          </div>
        ) : (
          <div className="space-y-3">
            {items.map(listing => (
              <div key={listing.id} className="relative">
                {formatDistance(listing.distance) && (
                  <span className="absolute -top-2 right-3 z-[1] px-2 py-0.5 rounded-full bg-white border border-gray-200 text-xs font-medium text-gray-700 shadow-sm">
                    {formatDistance(listing.distance)}
                  </span>
                )}
                {typeof ListingCard !== 'undefined' ? (
                  <ListingCard
                    listing={listing}
                    onClaim={onClaim}
                    onSelect={onListingClick}
                    user={user}
                  />
                ) : (
                  <div className="card cursor-pointer" onClick={() => onListingClick(listing)}>
                    <h4 className="font-semibold">{listing.title}</h4>
                    <p className="text-sm text-gray-600">{listing.description}</p>
                    <div className="flex justify-between mt-2">
                      <span>{listing.qty} {listing.unit}</span>
                      <span className={`status-${listing.status}`}>{listing.status}</span>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
