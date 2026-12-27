import {build} from "esbuild";
import {readFileSync} from "node:fs";
import {fileURLToPath} from "node:url";

// Patch only the scalar orientation shader from the locked NiiVue package.
// A dependency upgrade must explicitly revisit these assumptions. Both local
// and wheel builds use this script without changing node_modules.
const niivue = fileURLToPath(import.meta.resolve("@niivue/niivue"));
function patchShader(source) {
  const start = source.indexOf("var fragOrientShader = `");
  const end = source.indexOf("`;", start);
  if (start < 0 || end < 0) throw new Error("Missing NiiVue scalar orientation shader");
  let shader = source.slice(start, end);
  function replace(original, replacement, count = 1) {
    if (shader.split(original).length !== count + 1)
      throw new Error("Recheck NiiVue shader before building: " + original);
    shader = shader.replaceAll(original, replacement);
  }

  // Three-dimensional interpolation mixes RGB as well as alpha. Ensure a
  // transparent base voxel cannot leak bright color into nearby anatomy.
  const alpha = "FragColor.a = texture(modulationVol, vx.xyz).r;";
  replace(alpha, alpha + "\n\t\tif (layer < 1.0 && FragColor.a == 0.0) FragColor.rgb = vec3(0.0);");
  return source.slice(0, start) + shader + source.slice(end);
}

let patched = false;
await build({
  entryPoints:["voxelqc/static/volume.js"], bundle:true, format:"esm", outfile:"voxelqc/static/volume.bundle.js",
  plugins:[{
    name:"voxelqc-rendering",
    setup(builder) {
      builder.onLoad({filter:/index\.js$/}, ({path}) => {
        if (path !== niivue) return;
        const contents = patchShader(readFileSync(path, "utf8"));
        patched = true;
        return {contents};
      });
    },
  }],
});
if (!patched) throw new Error("The NiiVue renderer was not included in the viewer bundle");
