import {themes as prismThemes} from 'prism-react-renderer';
import type {Config} from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';

const config: Config = {
  title: 'OpenVoiceUI',
  tagline: 'The open-source voice AI that actually does work.',
  favicon: 'img/favicon.svg',

  // The two v4 flags that `v4: true` meant in Docusaurus 3.9. From 3.10 `v4: true` also turns on
  // the Rspack/SWC bundler (needs @docusaurus/faster), new storage keys and strict MDX.
  future: {
    v4: {
      removeLegacyPostBuildHeadAttribute: true,
      useCssCascadeLayers: true,
    },
  },

  url: 'https://mcerqua.github.io',
  baseUrl: '/OpenVoiceUI/',

  organizationName: 'MCERQUA',
  projectName: 'OpenVoiceUI',
  trailingSlash: false,

  onBrokenLinks: 'throw',
  onBrokenMarkdownLinks: 'warn',

  i18n: {
    defaultLocale: 'en',
    locales: ['en'],
  },

  presets: [
    [
      'classic',
      {
        docs: {
          path: '../docs',
          // docs/ also holds repository documents that are read on GitHub rather than
          // published on the site: contributor/maintainer docs, design plans, and internal
          // deployment notes. The first four globs are Docusaurus's defaults.
          exclude: [
            '**/_*.{js,jsx,ts,tsx,md,mdx}',
            '**/_*/**',
            '**/*.test.{js,jsx,ts,tsx}',
            '**/__tests__/**',
            'ARCHITECTURE.md',
            'VISION.md',
            'SETUP.md',
            'RELEASING.md',
            'REPO-ORGANIZATION.md',
            'plans/**',
            'jambot/**',
          ],
          sidebarPath: './sidebars.ts',
          routeBasePath: '/',
          editUrl: 'https://github.com/MCERQUA/OpenVoiceUI/edit/main/',
        },
        blog: false,
        theme: {
          customCss: './src/css/custom.css',
        },
      } satisfies Preset.Options,
    ],
  ],

  themeConfig: {
    image: 'img/social-card.jpg',
    colorMode: {
      defaultMode: 'dark',
      respectPrefersColorScheme: true,
    },
    navbar: {
      title: 'OpenVoiceUI',
      logo: {
        alt: 'OpenVoiceUI',
        src: 'img/favicon.svg',
      },
      items: [
        {
          type: 'docSidebar',
          sidebarId: 'docs',
          position: 'left',
          label: 'Docs',
        },
        {
          to: '/reference/api',
          label: 'API',
          position: 'left',
        },
        {
          href: 'https://github.com/MCERQUA/openvoiceui-plugins',
          label: 'Plugins',
          position: 'left',
        },
        {
          href: 'https://github.com/MCERQUA/OpenVoiceUI',
          label: 'GitHub',
          position: 'right',
        },
        {
          href: 'https://www.npmjs.com/package/openvoiceui',
          label: 'npm',
          position: 'right',
        },
      ],
    },
    footer: {
      style: 'dark',
      links: [
        {
          title: 'Docs',
          items: [
            {label: 'Getting Started', to: '/getting-started/installation'},
            {label: 'Canvas System', to: '/features/canvas-system'},
            {label: 'Plugin System', to: '/extending/plugin-system'},
            {label: 'API Reference', to: '/reference/api'},
          ],
        },
        {
          title: 'Community',
          items: [
            {label: 'GitHub Discussions', href: 'https://github.com/MCERQUA/OpenVoiceUI/discussions'},
            {label: 'Plugins Repository', href: 'https://github.com/MCERQUA/openvoiceui-plugins'},
            {label: 'Report an Issue', href: 'https://github.com/MCERQUA/OpenVoiceUI/issues'},
          ],
        },
        {
          title: 'More',
          items: [
            {label: 'Website', href: 'https://openvoiceui.com'},
            {label: 'npm', href: 'https://www.npmjs.com/package/openvoiceui'},
            {label: 'OpenClaw', href: 'https://openclaw.org'},
          ],
        },
      ],
      copyright: `Copyright ${new Date().getFullYear()} OpenVoiceUI Contributors. MIT Licensed.`,
    },
    prism: {
      theme: prismThemes.github,
      darkTheme: prismThemes.dracula,
      additionalLanguages: ['bash', 'json', 'python', 'yaml'],
    },
  } satisfies Preset.ThemeConfig,
};

export default config;
