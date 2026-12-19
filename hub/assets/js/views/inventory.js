/* INVENTORY — products, stock levels. Zero backing system today; general
   retail/e-commerce/product businesses expect this even though JamBot's
   current client base skews service-business (which has no products at
   all — see api.unknownMetric tiles below staying honest either way). */

import { pageHead, tiles, block, empty } from '../ui.js';

export async function overview({ api }) {
  return `
  ${pageHead({ eyebrow: 'Inventory', title: 'What you sell and have on hand',
    sub: 'Products, stock levels and what needs reordering.' })}
  ${tiles([
    api.unknownMetric('Products tracked', { note: 'No products added yet' }, { icon: 'inventory_2' }),
    api.unknownMetric('Low stock', { note: 'No stock levels recorded yet' }, { icon: 'warning' }),
    api.unknownMetric('Inventory value', { note: 'No products added yet' }, { icon: 'payments' })
  ])}
  ${block({ title: 'Needs reordering', icon: 'shopping_cart', body:
    empty({ icon: 'inventory_2', title: 'No stock alerts yet', note: 'Items running low or needing reorder will appear here once products and stock levels are tracked.' }) })}`;
}

export async function products() {
  return `
  ${pageHead({ eyebrow: 'Inventory', title: 'Products',
    sub: 'Your full catalog — pricing, SKUs, and what’s active.',
    actions: [{ label: 'Add a product', kind: 'primary', icon: 'add', create: 'product' }] })}
  ${block({ body: empty({ icon: 'inventory_2', title: 'No products added yet',
    note: 'Products you or your agent add will appear here.' }) })}`;
}

export async function stock() {
  return `
  ${pageHead({ eyebrow: 'Inventory', title: 'Stock alerts',
    sub: 'Anything running low or out, before your customers notice.' })}
  ${block({ body: empty({ icon: 'inventory_2', title: 'No stock alerts yet',
    note: 'Items below their reorder point will appear here.' }) })}`;
}
