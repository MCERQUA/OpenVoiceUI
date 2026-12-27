// domutils 4 holds the repairs but dropped two functions that css-select 4/5 and cheerio-select 2
// still call. This hands them back. Remove it once those packages ask for domutils 4 themselves.
'use strict';

const {isTag, hasChildren} = require('domhandler');

module.exports = {...require('domutils-4'), isTag, hasChildren};
