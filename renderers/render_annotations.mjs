#!/usr/bin/env node
/*
 * Render the currently visible tldraw annotation shapes to a transparent SVG.
 *
 * The actual shape renderers are shared with BigBlueButton's
 * bbb-export-annotations service so freehand, highlighter, text and geometric
 * shapes keep the same colors, sizing and transforms as the native playback.
 */

import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { pathToFileURL } from 'node:url';

const annotationsDir =
  process.env.BBB_ANNOTATIONS_DIR ||
  '/usr/local/bigbluebutton/bbb-export-annotations';
const require = createRequire(path.join(annotationsDir, 'package.json'));
const { createSVGWindow } = require('svgdom');
const { SVG, registerWindow } = await import(
  pathToFileURL(
    path.join(
      annotationsDir,
      'node_modules/@svgdotjs/svg.js/src/main.js',
    ),
  ).href
);

const [inputPath, outputPath] = process.argv.slice(2);
if (!inputPath || !outputPath) {
  console.error('usage: render_annotations.mjs <input.json> <output.svg>');
  process.exit(2);
}

const input = JSON.parse(fs.readFileSync(inputPath, 'utf8'));

const load = (relative) =>
  import(pathToFileURL(path.join(annotationsDir, relative)).href);

const [
  { Draw },
  { Highlight },
  { Line },
  { Arrow },
  { TextShape },
  { StickyNote },
  { createGeoObject },
] = await Promise.all([
  load('shapes/Draw.js'),
  load('shapes/Highlight.js'),
  load('shapes/Line.js'),
  load('shapes/Arrow.js'),
  load('shapes/TextShape.js'),
  load('shapes/StickyNote.js'),
  load('shapes/geoFactory.js'),
]);

const width = Number(input.width);
const height = Number(input.height);
const scale = Number(input.scale || 1);
if (!(width > 0 && height > 0)) {
  throw new Error(`invalid page dimensions: ${width}x${height}`);
}

const window = createSVGWindow();
const document = window.document;
registerWindow(window, document);

const canvas = SVG(document.documentElement)
  .size(width * scale, height * scale)
  .viewbox(0, 0, width, height)
  .attr({
    xmlns: 'http://www.w3.org/2000/svg',
    'xmlns:xlink': 'http://www.w3.org/1999/xlink',
  });

const shapes = (input.shapes || []).slice().sort((first, second) => {
  const a = String(first.index ?? '');
  const b = String(second.index ?? '');
  return a < b ? -1 : a > b ? 1 : 0;
});

for (const original of shapes) {
  const shape = { ...original };
  try {
    let renderer;
    switch (shape.type) {
      case 'draw':
        renderer = new Draw(shape);
        break;
      case 'highlight':
        shape.opacity = 0.3;
        renderer = new Highlight(shape);
        break;
      case 'text':
        if (!shape.props?.text || shape.props?.size == null) continue;
        renderer = new TextShape(shape);
        break;
      case 'geo':
        renderer = createGeoObject(shape);
        break;
      case 'line':
        renderer = new Line(shape);
        break;
      case 'arrow':
        renderer = new Arrow(shape);
        break;
      case 'note':
        renderer = new StickyNote(shape);
        break;
      case 'frame':
      case 'poll':
        // These live only on BBB's own whiteboard and are not used for
        // slide annotations.
        continue;
      default:
        continue;
    }
    canvas.add(await renderer.draw());
  } catch (error) {
    console.error(
      `annotation ${shape.id || '<unknown>'} (${shape.type}): ${error.message}`,
    );
  }
}

fs.writeFileSync(outputPath, canvas.svg());
