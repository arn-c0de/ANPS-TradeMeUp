/* Number fields: an English browser drops the comma, and 12,5 became 125 without a word.
   Here a typed comma is the decimal point. Fields of trades are text, see trade_numbers()
   in src/services/portfolio_csv.py. */
(function () {
    'use strict';
    let dropped = null;

    // 1.234,56 and 1,234.56; 1,234 stays as it is, it can mean both
    function normal(text) {
        const plain = text.replace(/\s/g, '');
        const comma = plain.lastIndexOf(','), dot = plain.lastIndexOf('.');
        if (comma < 0 || !/^-?[\d.,]+$/.test(plain)) { return null; }
        if (dot < 0) { return /^-?\d+,\d+$/.test(plain) && !/^-?[1-9]\d{0,2},\d{3}$/.test(plain) ? plain.replace(',', '.') : null; }
        return comma > dot ? plain.replace(/\./g, '').replace(',', '.') : plain.replace(/,/g, '');
    }
    window.tradeMeUpNormalNumber = normal;  // for the tests

    const isNumber = field => field.matches && field.matches('input[type="number"]:not(:disabled):not([readonly])');

    document.addEventListener('keydown', function (event) {
        const field = event.target;
        if (event.key !== ',' || event.ctrlKey || event.altKey || event.metaKey || !isNumber(field)) { return; }
        if ((1.5).toLocaleString(navigator.language).includes('.')) {
            event.preventDefault();
            document.execCommand('insertText', false, '.');
            return;
        }
        // Elsewhere the browser may take the comma itself and then reports an input
        dropped = field;
        setTimeout(function () {
            if (dropped === field && document.activeElement === field) { document.execCommand('insertText', false, '.'); }
            dropped = null;
        }, 0);
    }, true);
    document.addEventListener('input', function () { dropped = null; }, true);

    document.addEventListener('paste', function (event) {
        if (!isNumber(event.target) || !event.clipboardData) { return; }
        const text = normal(event.clipboardData.getData('text'));
        if (text === null) { return; }
        event.preventDefault();
        document.execCommand('insertText', false, text);
    }, true);
})();
