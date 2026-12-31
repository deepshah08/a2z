/* Unified A2Z Hub Navigation Bar — active pill auto-centering & edge fade cues */
(function () {
  'use strict';

  function initHubNav() {
    const nav = document.querySelector('.a2z-hub-nav');
    if (!nav) return;
    const scroller = nav.querySelector('.a2z-hub-nav-inner');
    if (!scroller) return;

    const active = scroller.querySelector('.a2z-hub-link.is-active');
    let userInteracted = false;

    const markInteracted = () => {
      userInteracted = true;
    };
    scroller.addEventListener('pointerdown', markInteracted, { passive: true });
    scroller.addEventListener('touchstart', markInteracted, { passive: true });
    scroller.addEventListener('wheel', markInteracted, { passive: true });

    const updateFades = () => {
      const maxScroll = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
      const hasLeft = scroller.scrollLeft > 2;
      const hasRight = maxScroll - scroller.scrollLeft > 2;
      nav.classList.toggle('has-fade-left', hasLeft);
      nav.classList.toggle('has-fade-right', hasRight);
    };

    const centerActive = () => {
      if (!active) {
        updateFades();
        return;
      }
      const maxScroll = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
      if (maxScroll <= 0) {
        scroller.scrollLeft = 0;
        updateFades();
        return;
      }
      const scrollerRect = scroller.getBoundingClientRect();
      const activeRect = active.getBoundingClientRect();
      const activeCenter =
        scroller.scrollLeft + (activeRect.left - scrollerRect.left) + activeRect.width / 2;
      const target = activeCenter - scroller.clientWidth / 2;
      // Instant assignment preserves vertical scrollY and respects prefers-reduced-motion.
      scroller.scrollLeft = Math.max(0, Math.min(maxScroll, Math.round(target)));
      updateFades();
    };

    centerActive();

    // Re-center once web fonts finish loading if the user has not scrolled manually.
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        if (!userInteracted) {
          centerActive();
        } else {
          updateFades();
        }
      });
    }

    scroller.addEventListener('scroll', updateFades, { passive: true });
    window.addEventListener('resize', () => {
      if (!userInteracted) {
        centerActive();
      } else {
        updateFades();
      }
    }, { passive: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initHubNav, { once: true });
  } else {
    initHubNav();
  }
})();
