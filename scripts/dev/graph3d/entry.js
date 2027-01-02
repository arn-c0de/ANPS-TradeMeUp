// What src/gui/assets/relationship_graph.js needs of three.js and 3d-force-graph.
import ForceGraph3D from '3d-force-graph';
import SpriteText from 'three-spritetext';
import { Group, Mesh, MeshBasicMaterial, TorusGeometry } from 'three';

window.Graph3D = { ForceGraph3D, SpriteText, Group, Mesh, MeshBasicMaterial, TorusGeometry };
