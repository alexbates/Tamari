// Explore search pagination
(function () {
    'use strict';
    const storageKey = 'exploreRecipesPerPage';
    const pageSizes = ['16', '32', '64'];
    // Retrieve and validate the saved recipes per page setting
    function getPageSize() {
        try {
            const saved = localStorage.getItem(storageKey);

            return pageSizes.includes(saved) ? saved : null;
        } catch (error) {
            return null;
        }
    }
    // Save the recipes per page setting
    function savePageSize(value) {
        if (!pageSizes.includes(value)) {
            return;
        }
        try {
            localStorage.setItem(storageKey, value);
        } catch (error) {
            // Pagination remains available when storage is disabled
        }
    }
    // Include the saved page size when submitting a new Explore search
    const searchPageSize = document.getElementById('explore-per-page');
    if (searchPageSize) {
        function updateSearchPageSize() {
            searchPageSize.value = getPageSize() || '';
        }
        updateSearchPageSize();
        searchPageSize.form.addEventListener('submit', updateSearchPageSize);
        window.addEventListener('pageshow', updateSearchPageSize);
    }
    // Recipes per page dropdown on the Explore search results page
    const pageSizeSelect = document.getElementById('recipes-per-page');
    if (!pageSizeSelect) {
        return;
    }
    const url = new URL(window.location.href);
    const requestedPageSize = url.searchParams.get('per_page');
    const savedPageSize = getPageSize();
    // Apply the saved preference when opening a direct search URL
    if (
        !url.searchParams.has('per_page') &&
        savedPageSize &&
        savedPageSize !== pageSizeSelect.value
    ) {
        url.searchParams.set('per_page', savedPageSize);
        window.location.replace(url.toString());
        return;
    }
    // Keep the dropdown synchronized with the server-rendered results
    const currentPageSize = pageSizes.includes(requestedPageSize)
        ? requestedPageSize
        : pageSizeSelect.querySelector('option[selected]').value;
    window.addEventListener('pageshow', function () {
        pageSizeSelect.value = currentPageSize;
    });
    // Change the recipes per page setting and return to the first page
    pageSizeSelect.addEventListener('change', function () {
        const perPage = pageSizeSelect.value;
        if (!pageSizes.includes(perPage)) {
            return;
        }
        savePageSize(perPage);
        const newUrl = new URL(window.location.href);
        newUrl.searchParams.set('per_page', perPage);
        newUrl.searchParams.set('page', '1');
        window.location.assign(newUrl.toString());
    });
})();