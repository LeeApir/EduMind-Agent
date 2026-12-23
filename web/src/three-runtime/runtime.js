import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';

// Track the resources actually used by this document. The owning iframe is
// also destroyed on exit, including any remaining animation callbacks.
const renderers = new Set();
const controllers = new Set();
const resources = new Set();
const NativeRenderer = THREE.WebGLRenderer;
class Renderer extends NativeRenderer {
  constructor(options) {
    try {
      super(options);
    } catch (error) {
      window.dispatchEvent(new Event('edumind-three-unavailable'));
      throw error;
    }
    renderers.add(this);
    this.domElement.addEventListener('webglcontextlost', event => {
      event.preventDefault();
      window.dispatchEvent(new Event('edumind-three-lost'));
    });
    const render = this.render.bind(this);
    this.render = (scene, camera) => {
      render(scene, camera);
      scene.traverse(node => {
        if (node.geometry) resources.add(node.geometry);
        for (const material of [].concat(node.material || [])) {
          resources.add(material);
          for (const value of Object.values(material)) if (value?.isTexture) resources.add(value);
        }
      });
      window.dispatchEvent(new Event('edumind-three-rendered'));
    };
  }
}
class Controls extends OrbitControls {
  constructor(camera, element) {
    super(camera, element);
    controllers.add(this);
  }
}
let disposed = false;
function dispose() {
  if (disposed) return;
  disposed = true;
  for (const control of controllers) control.dispose();
  for (const resource of resources) resource.dispose();
  for (const renderer of renderers) {
    renderer.dispose();
    renderer.forceContextLoss();
  }
  controllers.clear();
  resources.clear();
  renderers.clear();
}
window.addEventListener('pagehide', dispose, { once: true });
export const library = Object.freeze({ ...THREE, WebGLRenderer: Renderer });
export { Controls };
