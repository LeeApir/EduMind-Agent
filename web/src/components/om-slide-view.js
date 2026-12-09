// Runs inside the OpenMAIC sandbox and wraps the native slide renderer only.
globalThis.edumindWrapSlide = function wrapSlide(React, NativeSlide) {
  const wide = matchMedia('(min-width: 851px)');
  const subscribe = (notify) => {
    wide.addEventListener('change', notify);
    return () => wide.removeEventListener('change', notify);
  };
  const desktopSnapshot = () => wide.matches;
  const h = React.createElement;

  return function SlideView(props) {
    const { slide } = props;
    const desktop = React.useSyncExternalStore(subscribe, desktopSnapshot);
    const [enlargedSlide, setEnlargedSlide] = React.useState(null);
    const zoomed = desktop && enlargedSlide === slide;
    const bounds = desktop ? slide.edumindPlaybackBounds : undefined;
    const projected = React.useMemo(() => {
      if (!bounds) return slide;
      const { offsetX, offsetY, width, height } = bounds;
      return {
        ...slide,
        viewportSize: width,
        viewportRatio: height / width,
        elements: offsetX || offsetY ? slide.elements.map(element => ({
          ...element,
          left: element.left + offsetX,
          top: element.top + offsetY,
        })) : slide.elements,
      };
    }, [slide, bounds]);
    const viewport = React.useRef(null);
    const aspect = desktop && 1 / (projected.viewportRatio ?? .5625);
    React.useEffect(() => {
      setEnlargedSlide(null);
    }, [desktop, slide]);

    function stopSlideNavigation(event) {
      if (event.target === viewport.current && event.key.startsWith('Arrow')) event.stopPropagation();
    }

    return h('div', { className: 'edumind-slide-view' },
      h('div', {
        className: 'edumind-slide-viewport',
        'data-zoomed': zoomed ? '' : undefined,
        id: 'edumind-slide-viewport',
        style: aspect > 0 && Number.isFinite(aspect) ? { '--edumind-slide-aspect': aspect } : undefined,
        ref: viewport,
        tabIndex: zoomed ? 0 : undefined,
        role: zoomed ? 'region' : undefined,
        'aria-label': zoomed ? '放大的幻灯片，可滚动查看' : undefined,
        onKeyDown: stopSlideNavigation,
      }, h(NativeSlide, { ...props, slide: projected })),
      desktop && h('button', {
        className: 'edumind-slide-zoom',
        type: 'button',
        'aria-controls': 'edumind-slide-viewport',
        'aria-label': zoomed ? '回到整页' : '放大幻灯片',
        onClick: () => setEnlargedSlide(zoomed ? null : slide),
      }, zoomed ? '整页' : '放大'),
    );
  };
};
