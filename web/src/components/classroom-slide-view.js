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
    const aspect = desktop && 1 / (projected.viewportRatio ?? .5625);

    return h('div', {
      className: 'edumind-slide-viewport',
      style: aspect > 0 && Number.isFinite(aspect) ? { '--edumind-slide-aspect': aspect } : undefined,
    }, h(NativeSlide, { ...props, slide: projected }));
  };
};
