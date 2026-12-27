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

  // Interpolation mixes RGB as well as alpha. Ensure transparent padding
  // cannot leak palette colors into nearby anatomy or a cropped layer.
  const alpha = "FragColor.a = texture(modulationVol, vx.xyz).r;";
  replace(alpha, alpha + "\n\t\tif (FragColor.a == 0.0) FragColor.rgb = vec3(0.0);");

  // Use the actual width in either sign's palette. Only a flat range
  // needs the fallback; valid SI windows can be much narrower than 1e-5.
  replace("max(0.00001, abs(mx - mn))", "(mx == mn ? 0.00001 : abs(mx - mn))", 2);

  // Exact half-voxel ties land on integer texture boundaries. After the
  // float32 world transform, snap those ties to the higher native texel's
  // center, keeping the last support face inside. Match nativeVoxel().
  const transform = "vec4 vx = vec4(TexCoord.xy, coordZ, 1.0) * mtx;";
  replace(transform, transform + `
    vec3 dims = vec3(textureSize(intensityVol, 0));
    vec3 texel = vx.xyz * dims;
    vec3 edge = clamp(round(texel), vec3(0.0), dims);
    bvec3 tie = lessThanEqual(abs(texel - edge), dims * exp2(-20.0));
    vx.xyz = mix(vx.xyz, (min(edge, dims - 1.0) + 0.5) / dims, tie);`);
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
