/* Keep the last fully rendered frame visible while GeoJSON workers prepare a seek. */
(function(root,factory){const api=factory();if(typeof module==='object'&&module.exports)module.exports=api;root.VisFrameTransition=api;})(typeof globalThis!=='undefined'?globalThis:this,function(){
class FrameTransition{
 constructor(canvas,container,document){
  this.canvas=canvas;
  this.cover=document.createElement('canvas');
  this.cover.className='frame-transition';
  this.cover.setAttribute('aria-hidden','true');
  Object.assign(this.cover.style,{position:'absolute',inset:'0',width:'100%',height:'100%',pointerEvents:'none',display:'none'});
  container.appendChild(this.cover);
  this.context=this.cover.getContext('2d');
  this.available=false;
 }
 // WebGL buffers may be cleared after a render callback. Copy only inside that callback.
 remember(){
  if(!this.context||!this.canvas.width||!this.canvas.height)return;
  try{
   if(this.cover.width!==this.canvas.width)this.cover.width=this.canvas.width;
   if(this.cover.height!==this.canvas.height)this.cover.height=this.canvas.height;
   this.context.globalCompositeOperation='copy';
   this.context.drawImage(this.canvas,0,0);
   this.available=true;
  }catch(error){this.available=false;}
 }
 hold(){if(this.available)this.cover.style.display='';}
 release(){this.cover.style.display='none';}
 dispose(){this.cover.remove();this.cover.width=this.cover.height=0;this.available=false;this.context=null;}
}
return {FrameTransition};
});
