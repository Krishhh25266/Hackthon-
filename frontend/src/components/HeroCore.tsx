import { Canvas, useFrame } from '@react-three/fiber'
import { Float, RoundedBox, Sparkles, Text } from '@react-three/drei'
import { Suspense, useRef } from 'react'
import type { Group } from 'three'
import coreConcept from '../assets/business-core-concept.webp'

function Core() {
  const group = useRef<Group>(null)
  useFrame((state) => {
    if (!group.current) return
    group.current.rotation.y = state.clock.elapsedTime * .18 + state.pointer.x * .22
    group.current.rotation.x = state.pointer.y * .08
  })
  return <group ref={group}>
    <Float speed={1.3} rotationIntensity={.35} floatIntensity={.7}>
      <RoundedBox args={[2.1, 2.1, 2.1]} radius={.16} smoothness={4}>
        <meshPhysicalMaterial color="#245BFF" roughness={.18} metalness={.22} clearcoat={.9} emissive="#1238b8" emissiveIntensity={.25}/>
      </RoundedBox>
      <mesh position={[0, 0, 1.1]}><planeGeometry args={[1.15, 1.15]} /><meshBasicMaterial color="#ffffff" transparent opacity={.92}/></mesh>
      <TextSprite />
    </Float>
    <Float speed={1.8} floatIntensity={1.1} rotationIntensity={.2}><Card position={[-2.1, 1.45, -.2]} type="bars" /></Float>
    <Float speed={1.35} floatIntensity={.9} rotationIntensity={.25}><Card position={[2.0, 1.45, -.5]} type="dots" /></Float>
    <Float speed={1.65} floatIntensity={1} rotationIntensity={.35}><Card position={[2.15, -1.45, .1]} type="line" /></Float>
  </group>
}
function TextSprite(){ return <Text position={[0,0,1.14]} fontSize={.88} fontWeight={900} color="white" anchorX="center" anchorY="middle">B</Text> }
function Card({position, type}:{position:[number,number,number],type:string}) {
  return <group position={position}><RoundedBox args={[1.12, .92, .10]} radius={.12}><meshPhysicalMaterial color="#eff6ff" transparent opacity={.78} roughness={.1} metalness={.08}/></RoundedBox>
    {type==='bars' && [-.25,0,.25].map((x,i)=><mesh key={x} position={[x,-.12,.09]}><boxGeometry args={[.12,.22+i*.13,.05]}/><meshBasicMaterial color="#245BFF"/></mesh>)}
    {type==='dots' && [-.22,0,.22].map((x,i)=><mesh key={x} position={[x,(i-1)*.12,.09]}><circleGeometry args={[.075,24]}/><meshBasicMaterial color="#245BFF"/></mesh>)}
    {type==='line' && <mesh rotation={[0,0,-.48]} position={[0,0,.09]}><boxGeometry args={[.65,.07,.05]}/><meshBasicMaterial color="#245BFF"/></mesh>}
  </group>
}
export default function HeroCore(){ return <div className="hero-core" aria-label="Interactive 3D business intelligence visualization"><Canvas camera={{position:[0,0,8],fov:42}} dpr={[1,1.5]}><ambientLight intensity={1.5}/><pointLight position={[3,3,4]} intensity={12} color="#79a6ff"/><pointLight position={[-4,-2,2]} intensity={5} color="#a899ff"/><Suspense fallback={null}><Core/></Suspense><Sparkles count={42} scale={7} size={1.8} speed={.25} color="#80a8ff"/></Canvas><img src={coreConcept} alt="" aria-hidden="true" /></div> }
