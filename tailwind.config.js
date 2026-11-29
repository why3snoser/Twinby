/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        bg: '#05060a',
        surface: '#0d0e14',
        card: '#101116',
        border: 'rgba(245,239,226,0.14)',
        accent: '#f5efe2',
        'accent-light': '#faf6ed',
        'accent-glow': 'rgba(245,239,226,0.13)',
        pink: '#f5efe2',
        success: '#c4dec4',
        danger: '#F0647A',
        warning: '#E5C878',
        text: '#f5efe2',
        'text-muted': 'rgba(245,239,226,0.65)',
      },
      fontFamily: {
        sans: ['Onest', '-apple-system', 'BlinkMacSystemFont', 'system-ui', 'sans-serif'],
      },
      backgroundImage: {
        'gradient-accent': 'linear-gradient(135deg, #f5efe2, #e5dccb)',
        'gradient-card': 'linear-gradient(135deg, rgba(245,239,226,0.10), rgba(165,151,129,0.04))',
        'gradient-success': 'linear-gradient(135deg, #f5efe2, #faf6ed)',
      },
      boxShadow: {
        glow: '0 0 32px rgba(245,239,226,0.16)',
        'glow-sm': '0 0 14px rgba(245,239,226,0.12)',
        card: '0 6px 24px rgba(0,0,0,0.45)',
        glass: 'inset 0 1px 0 rgba(255,255,255,0.06), 0 8px 24px rgba(0,0,0,0.4)',
      },
      animation: {
        'fade-in': 'fadeIn 0.3s ease-out',
        'slide-up': 'slideUp 0.3s ease-out',
        'pulse-slow': 'pulse 3s cubic-bezier(0.4, 0, 0.6, 1) infinite',
      },
      keyframes: {
        fadeIn: { from: { opacity: '0', transform: 'translateY(4px)' }, to: { opacity: '1', transform: 'translateY(0)' } },
        slideUp: { from: { opacity: '0', transform: 'translateY(20px)' }, to: { opacity: '1', transform: 'translateY(0)' } },
      },
    },
  },
  plugins: [],
}