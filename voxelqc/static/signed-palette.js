export const signedColors = {negative: ["#0000ff", "#00ff00"], positive: ["#ff0000", "#ffff00"]};

function signedPalette(colors) {
  const channels = [1, 3, 5].map(start => colors.map(color => parseInt(color.slice(start, start + 2), 16)));
  return {I:[0, 1, 255], R:[channels[0][0], ...channels[0]], G:[channels[1][0], ...channels[1]],
    B:[channels[2][0], ...channels[2]], A:[0, 255, 255]};
}

export const signedPalettes = {
  negative: signedPalette([...signedColors.negative].reverse()),
  positive: signedPalette(signedColors.positive),
};
